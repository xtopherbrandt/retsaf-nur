import datetime
from contextlib import asynccontextmanager
from dataclasses import replace
from zoneinfo import ZoneInfo

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from runcoach_api import __version__, db
from runcoach_api.imports.archive import screen_file_id
from runcoach_api.ingestion import fit_parser, overnight
from runcoach_api.ingestion.daily_resting_hr import MONITORING_FILE_TYPE, day_readings
from runcoach_api.ingestion.exceptions import (
    DuplicateSessionError,
    FitParseFailure,
    MissingCanonicalFieldError,
    NotAFitFileError,
    OvernightSeriesError,
    TooManyRecordsError,
    http_status_detail,
)
from runcoach_api.ingestion.pipeline import ingest_fit_bytes
from runcoach_api.metrics import hrv_trend
from runcoach_api.schemas import (
    Band,
    Baseline,
    DatasetSummary,
    Disagreement,
    ExcludedReading,
    HealthResponse,
    HrvPoint,
    HrvTrendResponse,
    IncludedReading,
    IngestResponse,
    IngestRestingHr,
    IngestSkipped,
    RestingHrDay,
    Thresholds,
)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
# POST /imports carries a whole export archive, so it gets its own ceiling.
IMPORT_MAX_BYTES = 1024 * 1024 * 1024
_IMPORT_PATHS = frozenset({"/imports", "/imports/"})

# The precheck compares the request's declared Content-Length -- which
# includes multipart boundary markers and part headers on top of the
# file's own bytes -- against MAX_UPLOAD_BYTES, which caps the *file's*
# byte count exactly (as create_session's own read(MAX_UPLOAD_BYTES + 1)
# check enforces). A single-field, single-file /sessions upload needs at
# most a few hundred bytes of multipart framing, so this allowance is
# generous headroom for that framing, not a second size cap: a file
# right at MAX_UPLOAD_BYTES must still pass the precheck and reach
# create_session's exact byte-for-byte check, rather than being
# falsely rejected a few bytes early by request-level framing overhead.
_MULTIPART_FRAMING_ALLOWANCE_BYTES = 64 * 1024


class ContentLengthLimitMiddleware:
    """Rejects an oversized upload by its declared ``Content-Length``
    header before Starlette's multipart parser ever runs.

    M1 (sprint-002 review): ``create_session``'s own
    ``file.file.read(MAX_UPLOAD_BYTES + 1)`` guard only stops FIT
    parsing/DB writes on an oversized file -- it runs too late to stop
    the buffering itself. By the time that line executes, FastAPI has
    already resolved the ``UploadFile = File(...)`` dependency, which
    means Starlette's ``MultiPartParser`` has already consumed the
    entire request body and spooled it to a ``SpooledTemporaryFile``
    (spilling to disk past its 1MB in-memory threshold -- confirmed by
    reading the vendored source, ``.venv/.../starlette/formparsers.py``:
    ``MultiPartParser.max_part_size`` caps the size of an individual
    multipart *part*, never the total size of a file part, so nothing
    in Starlette itself stops an arbitrarily large file body from being
    received and buffered before a route ever runs).

    This middleware runs ahead of routing/parsing and rejects a request
    whose ``Content-Length`` already exceeds the cap (plus a small
    multipart-framing allowance -- see
    ``_MULTIPART_FRAMING_ALLOWANCE_BYTES``) -- for that request,
    ``receive()`` (and therefore multipart buffering) never happens. It
    does not close the full gap: a client using chunked
    transfer-encoding sends no ``Content-Length`` header at all and is
    not caught here. That residual gap is accepted rather than closed
    with a full ASGI-level streaming body-size limit -- see F003's
    Decision Log, 2026-09-03 "M1 upload buffering" entry for why, given
    this feature's local-first single-athlete deployment model. The
    same gap applies to ``/imports``.

    The ceiling is chosen per request: ``/imports`` and ``/imports/``
    get ``IMPORT_MAX_BYTES`` and every other path gets
    ``MAX_UPLOAD_BYTES``; the middleware takes no ceiling of its own.
    Both constants are read when a request arrives, not when the
    middleware stack is built, and the 413 text names the limit that
    applied.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    def _limit_for(self, path: str) -> int:
        if path in _IMPORT_PATHS:
            return IMPORT_MAX_BYTES
        return MAX_UPLOAD_BYTES

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        content_length = Headers(scope=scope).get("content-length")
        if content_length is not None:
            try:
                declared_bytes = int(content_length)
            except ValueError:
                declared_bytes = None
            limit = self._limit_for(scope.get("path", ""))
            precheck_ceiling = limit + _MULTIPART_FRAMING_ALLOWANCE_BYTES
            if declared_bytes is not None and declared_bytes > precheck_ceiling:
                response = PlainTextResponse(
                    f"upload exceeds {limit} byte limit", status_code=413
                )
                await response(scope, receive, send)
                return

        await self.app(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        # F020: a job the previous process left active is marked interrupted, here only (never in
        # init_schema, which every ingest calls). import_job is imported with the /imports routes.
        import_job.recover_at_startup(conn, db._load_config_cached().data_dir)
    finally:
        conn.close()
    yield


app = FastAPI(title="Run Coaching API", lifespan=lifespan)
app.add_middleware(ContentLengthLimitMiddleware)


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok", version=__version__)


@app.post(
    "/sessions",
    response_model=IngestResponse,
    status_code=201,
    response_model_exclude_none=True,
    responses={
        200: {
            "model": IngestSkipped | IngestRestingHr,
            "description": "Skipped: nothing stored. Or a monitoring file's resting heart rate readings.",
        }
    },
)
def create_session(
    file: UploadFile = File(...),  # noqa: B008 -- FastAPI's parameter idiom
    resting_capture: bool = Form(False),
    runs_and_captures_only: bool = Form(False),
) -> IngestResponse | Response:
    """Ingest one uploaded FIT file.

    ``resting_capture`` is F004's upload-time Tier-1 declaration: the athlete
    saying *this* file was a resting-HRV capture. It exists because the config
    path cannot rescue a file already recorded on the wrong activity profile,
    and adding a name to ``resting_hrv_profile_names`` reclassifies nothing
    already stored.

    Optional and defaulting to ``False``, so an upload that sends only the file
    part -- every client that predates the amendment -- keeps working
    unchanged. It is a real ``bool`` rather than a string the route
    reinterprets, so ``"true"``/``"1"``/``"on"``/``"yes"`` and their negatives
    are coerced by pydantic and anything else is a 422: the one input on this
    path that carries nothing but the athlete's intent must never be guessed
    at.

    ``runs_and_captures_only`` (F022) applies the archive import's rule to this
    one file: ``imports.archive.screen_file_id`` before decoding, then
    ``imports.job.keep_session`` on the classified session. A file the rule does
    not keep is a 200 ``IngestSkipped`` and nothing is stored; a ``file_id`` the
    screen fails is a 400 with the screen's detail; otherwise the replies are the
    usual ones, and the 201 carries ``filter_applied: true``. The switch with
    ``resting_capture`` is a 422: a declaration that bypasses the rule and a
    request to apply it contradict each other. Without the switch an activity's
    reply is as before it existed (no ``filter_applied`` key); an HRV_STATUS file's is not.

    Every upload is screened (one ``file_id`` read). An HRV_STATUS file (F028)
    takes the night path, with or without the switch: ``overnight.map_night``,
    then ``db.persist_night``. A night is a 201 (``filter_applied: true`` only
    with the switch, ``replaced_session_id`` only when it replaced a stored
    re-summary of the same night); a file without a night is a 200
    ``IngestSkipped`` with reason ``no_night``, ``file_type: "hrv_status"`` and
    ``filter_applied`` saying whether the switch was sent; the same night
    again, or an earlier re-summary of a stored one, is a 409 naming the stored
    id; a decode fault or a faulty series is a 400; ``resting_capture`` with an
    HRV_STATUS file is a 422. Any other screen outcome takes the activity path
    above; without the switch a file the screen fails still reaches
    ``ingest_fit_bytes``, so its reply is the pipeline's own.

    A watch's all-day file (``file_id`` type ``monitoring_b``, F036) is decoded
    to its end with ``fit_parser.decode`` and read with
    ``daily_resting_hr.day_readings``, with or without the switch. One or more
    usable readings are written by ``db.persist_resting_hr``, all in one
    transaction, and the reply is a 200 ``IngestRestingHr``: one ``days`` entry
    per local day, ordered by ``day``, each the file's reading and ``stored``,
    ``updated`` or ``unchanged`` (the stored row stands; the entry still shows
    the file's reading). The same file again is a 200 with every day ``unchanged``,
    never a 409. ``resting_capture`` with such a file is a 422 and nothing is written.
    A file the decoder refuses is refused whole, with or without the switch: a 400, or
    a 413 for a decode ceiling, with the decoder's reason, except a file with bytes
    after its CRC, which is answered with a 500, as an activity with the same tail is.
    A file with no usable reading is answered as any other ``non_activity`` file: with
    the switch the 200 ``IngestSkipped``, without it the pipeline's own reply.

    Every 200 is a ``JSONResponse``, of ``IngestSkipped`` with ``None`` keys
    dropped or of ``IngestRestingHr`` with every key served; the route's
    ``response_model`` is ``IngestResponse`` alone, so the served 201 names
    that component and nothing else.
    """
    raw = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"upload exceeds {MAX_UPLOAD_BYTES} byte limit")
    if runs_and_captures_only and resting_capture:
        # RequestValidationError is imported with the /me routes below, as update_me raises it.
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("body", "runs_and_captures_only"),
                    "msg": "Value error, runs_and_captures_only cannot be combined with resting_capture",
                    "input": runs_and_captures_only,
                }
            ]
        )
    screen = screen_file_id(raw)
    if screen.outcome == "hrv_status":
        if resting_capture:
            raise RequestValidationError(
                [
                    {
                        "type": "value_error",
                        "loc": ("body", "resting_capture"),
                        "msg": "Value error, resting_capture cannot be declared for an HRV_STATUS file",
                        "input": resting_capture,
                    }
                ]
            )
        return _create_night(raw, filter_applied=runs_and_captures_only)
    if screen.outcome == "non_activity" and screen.file_type == MONITORING_FILE_TYPE:
        stored = _create_resting_hr(
            raw, resting_capture=resting_capture, filter_applied=runs_and_captures_only
        )
        if stored is not None:
            return stored
    kept_sessions: list = []
    try:
        if not runs_and_captures_only:
            result = ingest_fit_bytes(raw, resting_capture_override=resting_capture)
        else:
            if screen.outcome == "failed":
                raise HTTPException(400, screen.detail)
            if screen.outcome == "non_activity":
                return _skipped(reason="non_activity", file_type=screen.file_type, filter_applied=True)

            def keep(session) -> bool:
                kept_sessions.append(session)
                # import_job is imported with the /imports routes below, as lifespan uses it.
                return import_job.keep_session(session)

            result = ingest_fit_bytes(raw, resting_capture_override=False, keep=keep)
    except (
        NotAFitFileError,
        FitParseFailure,
        TooManyRecordsError,
        MissingCanonicalFieldError,
        DuplicateSessionError,
    ) as exc:
        # One mapping, shared with the archive import's per-file rows, so the
        # two cannot drift: 400 for a file that is not FIT, does not parse or
        # lacks a canonical field; 413 for a decode ceiling, naming the
        # quantity that overflowed (the byte cap's bucket, one status); 409
        # naming the session a duplicate already is.
        status, detail = http_status_detail(exc)
        raise HTTPException(status, detail) from exc
    if not runs_and_captures_only:
        return IngestResponse(session_id=result.session_id, quality_flags=result.quality_flags)
    if result.skipped:
        return _skipped(reason="skipped_sport", sport=import_job._skip_label(kept_sessions[-1]), filter_applied=True)
    return IngestResponse(
        session_id=result.session_id, quality_flags=result.quality_flags, filter_applied=True
    )


def _skipped(**fields) -> Response:
    """``POST /sessions``'s 200 for a skip: an ``IngestSkipped`` body, its ``None`` keys dropped.

    A ``JSONResponse`` of its own, so the route's ``response_model`` stays
    ``IngestResponse`` alone. JSONResponse is imported with the /me routes
    below, as their validation handler uses it.
    """
    body = IngestSkipped(skipped=True, **fields)
    return JSONResponse(status_code=200, content=body.model_dump(mode="json", exclude_none=True))


def _create_resting_hr(raw: bytes, *, resting_capture: bool, filter_applied: bool) -> Response | None:
    """The monitoring path of ``POST /sessions`` (the replies are in its docstring).

    ``None`` when the file decodes and holds no usable reading: the caller then
    answers as for any other ``non_activity`` file. A header error the decoder
    raises for bytes after the file's CRC is not one ``http_status_detail``
    maps, and escapes here as it does on the activity path.
    """
    try:
        readings = day_readings(fit_parser.decode(raw))
    except (NotAFitFileError, FitParseFailure, TooManyRecordsError) as exc:
        status, detail = http_status_detail(exc)
        raise HTTPException(status, detail) from exc
    if not readings:
        return None
    if resting_capture:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("body", "resting_capture"),
                    "msg": (
                        "Value error, resting_capture cannot be declared for a monitoring file"
                        " with a resting heart rate reading"
                    ),
                    "input": resting_capture,
                }
            ]
        )
    conn = db.get_connection()
    try:
        # As ingest_fit_bytes does: a store the lifespan never initialised gains its tables here.
        db.init_schema(conn)
        changes = db.persist_resting_hr(conn, readings)
    finally:
        conn.close()
    body = IngestRestingHr(
        resting_hr=True,
        file_type=MONITORING_FILE_TYPE,
        filter_applied=filter_applied,
        days=[
            RestingHrDay(
                day=reading.day,
                watch=reading.watch,
                watch_serial=reading.watch_serial,
                state=reading.state,
                garmin_day_bpm=reading.garmin_day_bpm,
                garmin_7day_avg_bpm=reading.garmin_7day_avg_bpm,
                change=change,
            )
            for reading, change in changes
        ],
    )
    # Every key is served: an absent 7-day figure is null, not dropped.
    return JSONResponse(status_code=200, content=body.model_dump(mode="json"))


def _create_night(raw: bytes, *, filter_applied: bool) -> IngestResponse | Response:
    """The night path of ``POST /sessions`` for an HRV_STATUS file (the replies are in its docstring)."""
    try:
        mapped = overnight.map_night(raw)
        if isinstance(mapped, overnight.NoNight):
            return _skipped(reason=mapped.reason, file_type="hrv_status", filter_applied=filter_applied)
        conn = db.get_connection()
        try:
            # As ingest_fit_bytes does: a store the lifespan never initialised gains its tables here.
            db.init_schema(conn)
            write = db.persist_night(conn, mapped)
        finally:
            conn.close()
    except (
        NotAFitFileError,
        FitParseFailure,
        TooManyRecordsError,
        MissingCanonicalFieldError,
        OvernightSeriesError,
        DuplicateSessionError,
    ) as exc:
        status, detail = http_status_detail(exc)
        raise HTTPException(status, detail) from exc
    return IngestResponse(
        session_id=write.session_id,
        quality_flags=list(mapped.session.quality_flags),
        filter_applied=True if filter_applied else None,
        replaced_session_id=write.replaced_session_id,
    )


@app.get("/sessions/{session_id}")
def get_session(session_id: str) -> dict:
    conn = db.get_connection()
    try:
        detail = db.get_session_detail(conn, session_id)
    finally:
        conn.close()

    if detail is None:
        raise HTTPException(404, f"session {session_id} not found")

    return detail


@app.delete("/sessions/{session_id}", status_code=204, response_class=Response)
def delete_session(session_id: str) -> Response:
    """Remove one session and every row that hangs off it.

    The recovery path out of F004's 2026-09-06 upgrade window: a capture
    ingested before the athlete added their activity-profile name to
    ``api.toml`` carries no reading, adding the name reclassifies
    nothing already stored, and ``UNIQUE (source_device, start_time)``
    answered a re-upload with a 409. Deleting the session frees that
    slot, so *configure, delete, upload again* actually works. The 409
    itself is unchanged -- this route is what makes it survivable, not a
    relaxation of it.

    404 on an unknown id, matching ``get_session``'s message shape; the
    id is otherwise unvalidated, since it reaches nothing but a bound
    parameter in a ``DELETE ... WHERE session_id = ?``.
    """
    conn = db.get_connection()
    try:
        deleted = db.delete_session(conn, session_id)
    finally:
        conn.close()

    if not deleted:
        raise HTTPException(404, f"session {session_id} not found")

    # An explicit empty 204 rather than a serialized ``None``: a 204 must
    # carry no body at all, and returning None through the default JSON
    # response class would emit a four-byte ``null``.
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# GET /metrics/hrv (F005, T085)
# ---------------------------------------------------------------------------

#: How far past a local day's midnight-UTC anchor the row read is padded, so
#: the whole local day is covered in any zone (UTC+14 through UTC-12) before
#: ``hrv_trend`` buckets each row with ``astimezone(zone)``. ``read_hrv_rows``
#: deliberately does no day arithmetic; the padding is the caller's.
_HRV_READ_PADDING = datetime.timedelta(hours=26)
#: The route reads back to ``from - 126`` local days, not ``from - 66``: the
#: sustained-tier-change rule (T092) reads the highest-fidelity tier with
#: >= 14 days in the *previous* baseline window ``[D-126, D-67]`` (HRV-38,
#: clause (b)) and compares, and a read that stops at
#: ``D-66`` leaves that window empty -- which reads as "thin", never as a
#: change, so ``reset_reason: tier_change`` would be silently unreachable
#: through the endpoint (IDEA-045). The extra rows come back from
#: ``build_series`` as ``outside_windows`` and are trimmed from ``excluded[]``.
#: It is not widened further for the coverage-gap rule: a layoff longer than
#: this is told from a new athlete by ``db.earliest_hrv_reading``, one scalar
#: read beside the rows (T096, review cycle 3 G13).
_HRV_READ_BACK_DAYS = 2 * hrv_trend.BASELINE_DAYS + hrv_trend.WINDOW_DAYS - 1
#: The longest ``[from, to]`` the per-day series will be built over (T091):
#: ``to - from`` greater than this is a 422. Nothing else bounds the loop, and
#: a year plus a day is every chart the UI draws; 367 evaluations of a pure
#: function over a single athlete's rows is still cheap, but unbounded is not.
_HRV_MAX_RANGE_DAYS = 366


def _utcnow() -> datetime.datetime:
    """The clock seam: the current aware UTC instant. Patched by the tests
    that freeze time; nothing else reads the clock."""
    return datetime.datetime.now(datetime.UTC)


def _today_in(zone: ZoneInfo) -> datetime.date:
    """The athlete's local today -- the default ``to``. Resolved from the
    configured zone, not the machine's: at 13:00Z it is already tomorrow in
    Auckland, and a verdict about the wrong day is the defect
    ``athlete_timezone`` exists to prevent."""
    return _utcnow().astimezone(zone).date()


def _midnight_utc(day: datetime.date) -> datetime.datetime:
    """The aware UTC midnight that opens ``day``: the anchor both read bounds
    are padded from."""
    return datetime.datetime.combine(day, datetime.time.min, tzinfo=datetime.UTC)


def _shifted(instant: datetime.datetime, delta: datetime.timedelta) -> datetime.datetime:
    """``instant + delta``, clamped to the calendar's edge it would cross."""
    try:
        return instant + delta
    except OverflowError:
        if delta < datetime.timedelta(0):
            return datetime.datetime.min.replace(tzinfo=datetime.UTC)
        return datetime.datetime.max.replace(tzinfo=datetime.UTC)


def hrv_read_range(from_: datetime.date, to: datetime.date) -> tuple[str, str]:
    """The inclusive UTC ``start_time`` bounds handed to ``db.read_hrv_rows``:
    ``[from - 126d - 26h, (to + 1d) + 26h]``, spelled ``+00:00`` exactly as
    the rows are stored (never ``Z``: it does not compare against ``+00:00``).

    ``from`` anchors the lower bound so T091's per-day loop over ``[from,
    to]`` reads once; for this task's single verdict ``from == to`` by
    default and the bound is ``to - 126d - 26h``.

    Both bounds are clamped to the calendar: ``to=9999-12-31`` is a valid
    date whose padded end does not exist, and a far-future or far-past
    request is ``hrv_unavailable``, not a 500 (the adversarial table's
    far-future row found the overflow).
    """
    back = datetime.timedelta(days=_HRV_READ_BACK_DAYS) + _HRV_READ_PADDING
    forward = datetime.timedelta(days=1) + _HRV_READ_PADDING
    start = _shifted(_midnight_utc(from_), -back)
    end = _shifted(_midnight_utc(to), forward)
    return start.isoformat(), end.isoformat()


def _withhold_future(
    verdict: hrv_trend.HrvVerdict, day: datetime.date, today: datetime.date
) -> hrv_trend.HrvVerdict:
    """A day strictly after the athlete's local ``today`` asserts no verdict
    (F005: "no suppression is asserted about a day that has not happened").

    The clock is the route's, not the module's: ``hrv_trend.judge`` knows
    only the rows, and for any ``to`` up to four days after the last capture
    the judged window ``[to-6, to]`` still holds three or more readings on an
    intact baseline, so left alone it says ``hrv_suppressed`` about a day
    that has not happened (sprint-005 review, M1 -- the only future-date
    test used ``D + 400``, where every row is ``outside_windows`` and the
    verdict is unavailable for an unrelated reason). The verdict is replaced
    with ``hrv_unavailable`` (``day_not_happened``) and ``below_by`` with
    ``None``; everything that *produced* them -- the band,
    the baseline, ``readings_in_window``, the week's mean -- is left as
    computed, because the band is a property of the baseline ``[d-66, d-7]``
    (which lies wholly in the past) and the contract's ``points[]`` draws it
    on days with no reading (T091), and because the verdict must remain
    reproducible by hand from the response (``research/00`` PRIN-12; the
    inputs it does not serve are PRIN-12's OPEN exceptions, PRIN-24 and PRIN-27).

    **``unavailable_reason`` (T137).** Overridden to ``REASON_DAY_NOT_HAPPENED``
    whenever this replaces the verdict, regardless of whichever of ``judge``'s own four
    causes the pure rule reported (including ``None``, on a day that would
    otherwise have read ``hrv_normal`` or ``hrv_suppressed``): the fields that
    would explain those causes are still reported as computed, so the only
    claim actually true of *this* response is that the day has not happened
    yet -- not, say, that the baseline is unestablished, which for a
    near-future day it usually is not."""
    if day <= today:
        return verdict
    return replace(
        verdict,
        verdict=hrv_trend.VERDICT_UNAVAILABLE,
        below_by=None,
        unavailable_reason=hrv_trend.REASON_DAY_NOT_HAPPENED,
    )


def _judge_days(
    rows: list[dict],
    zone: ZoneInfo,
    from_: datetime.date,
    to: datetime.date,
    today: datetime.date,
    earliest_start_time: str | None = None,
) -> list[tuple[hrv_trend.SingleDatasetView, hrv_trend.HrvVerdict]]:
    """Every local day in ``[from, to]``, in order, judged against its own
    baseline ``[d-66, d-7]`` by the pure computation over the one set of
    ``rows`` -- ~30 evaluations of a function of ``target_date`` for a month's
    chart, done plainly (no caching, no incremental trick) -- and then held
    against ``today``, the athlete's local date resolved once per request:
    a day after it carries no verdict (``_withhold_future``). The last pair
    is ``to``'s, and it is the one the verdict blocks are rendered from, so
    the last point and ``band`` are the same objects rather than two
    computations. ``earliest_start_time`` is the store's earliest reading
    (``db.earliest_hrv_reading``), handed to every day alike: it is a
    property of the store, not of the day.

    **Selection runs per judged day** (F006, T155; AC14). ``build_series``
    returns one dataset per source tier, and ``judge`` takes one: the
    dataset handed to it and rendered is the one ``hrv_trend.select_dataset``
    selects for that day -- the highest-fidelity judgeable dataset the recency
    gate did not skip -- or the presentation fallback when
    none was selected (AC9), flattened onto the F005 series shape by
    ``hrv_trend.selected_view``. Nothing else here is a function of which
    dataset was chosen, and **that is why every point names its own**
    (T159, ``_point``): two adjacent days of one chart can be drawn against
    two different instruments, and the view alone cannot say so.

    Raises ``OverflowError`` where a day's windows reach past the calendar's
    origin; the route names that as the parameters' problem."""
    judged = []
    for offset in range((to - from_).days + 1):
        day = from_ + datetime.timedelta(days=offset)
        datasets = hrv_trend.build_series(rows, zone, day, earliest_start_time)
        series = hrv_trend.selected_view(datasets)  # F006 selection (T155); T159 renders datasets[]
        judged.append((series, _withhold_future(hrv_trend.judge(series), day, today)))
    return judged


def _band(band: hrv_trend.Band | None) -> Band | None:
    """The contract's ``Band`` from the module's, or null. One renderer, so
    the response's ``band`` and every ``datasets[].band`` are built the same
    way rather than twice."""
    if band is None:
        return None
    return Band(mean=band.mean, half_width=band.half_width, lo=band.lo, hi=band.hi, floored=band.floored)


def _point(series: hrv_trend.SingleDatasetView, verdict: hrv_trend.HrvVerdict) -> HrvPoint:
    """One day of the contract's ``points[]``: the reading the day's own
    series holds for it (null when none), the band the day's own baseline
    asserts (all three null together when it cannot build one), and **the
    dataset that band came from** (F006 AC14, T159). The band comes from
    ``judge`` -- the same call that decides ``to``'s verdict -- so the last
    point and ``band`` are the same floats, not two computations.

    ``dataset`` is ``series.tier``: the tier of the dataset ``selected_view``
    presented for **this** day, which is the selection's when there is one
    and the presentation fallback's when there is not. Selection is run per
    judged day and reads nothing from yesterday, so the name can change
    between adjacent points -- and when it does the band steps by the
    systematic bias between the two tiers, which is exactly the reading a
    chart would otherwise draw as a change in the athlete (``CRITIC-F005``
    priority 3). It is null only on the empty view, where no reading of any
    tier exists in ``[d-66, d]``; a dataset with one baseline reading has a
    tier and no band, so ``dataset`` is non-null there while the other three
    are null."""
    reading = next((r for r in series.series if r.date == series.target_date), None)
    band = verdict.band
    return HrvPoint(
        date=series.target_date,
        ln_rmssd=None if reading is None else hrv_trend.ln_rmssd(reading),
        baseline=None if band is None else band.mean,
        swc_low=None if band is None else band.lo,
        swc_high=None if band is None else band.hi,
        dataset=series.tier,
    )


def _band_readings(selection: hrv_trend.Selection | None) -> dict[str, hrv_trend.BandReading]:
    """``Selection.band_readings`` keyed by tier, empty when there is no
    selection. One builder, so ``_datasets`` and ``_disagreed_with`` read the
    same mapping instead of each constructing it -- a dataset's ``week_days``
    is one number wherever it is rendered, not two derivations that agree."""
    if selection is None:
        return {}
    return {r.tier: r for r in selection.band_readings}


def _datasets(series: hrv_trend.SingleDatasetView) -> list[DatasetSummary]:
    """Every dataset of the day's series, in fidelity order (F006 AC1/AC2/
    AC10, T159) -- the block that makes the retained losers legible.

    Nothing is recomputed here. ``tier``, ``n``, ``band``, ``established``
    and the per-dataset ``reset_on``/``reset_reason`` are the dataset's own
    fields (``build_series``); ``week_days``, ``week_mean`` and ``below``
    are ``Selection.band_readings`` (``read_against_band``, T157), which
    asks ``judge`` for each dataset's band and week mean so there is **one**
    arithmetic rather than a second derivation of it; ``last_read`` is the
    selection's own ``_last_read`` over the baseline-window slice, the same
    mapping the recency gate was applied to. ``fidelity_rank`` is the tier's
    index in ``hrv_trend.TIER_FIDELITY`` -- the ordinal that arbitrates
    selection, not a confidence weight, which spec 03 3.7.4 computes none of
    in this section (see ``DatasetSummary.fidelity_rank``).

    A dataset with no baseline-window reading has no ``last_read`` entry and
    renders null; one with no judged-week reading has ``week_days`` 0 and a
    null ``week_mean``. ``selection`` is set by ``selected_view`` on every
    view it builds, the empty one included, so the band readings are always
    present for the datasets that exist.
    """
    selection = series.selection
    readings = _band_readings(selection)
    last_read = selection.last_read if selection is not None else {}
    summaries = []
    for dataset in series.datasets:
        tier = dataset.tier or ""
        reading = readings.get(tier)
        summaries.append(
            DatasetSummary(
                tier=tier,
                n=dataset.n,
                established=dataset.established,
                band=_band(dataset.band),
                fidelity_rank=hrv_trend.TIER_FIDELITY.index(tier),
                last_read=last_read.get(tier),
                week_days=0 if reading is None else reading.week_days,
                week_mean=None if reading is None else reading.week_mean,
                below=None if reading is None else reading.below,
                reset_on=dataset.reset_on,
                reset_reason=dataset.reset_reason,
            )
        )
    return summaries


def _disagreed_with(
    series: hrv_trend.SingleDatasetView, verdict: hrv_trend.HrvVerdict
) -> list[Disagreement]:
    """The datasets on the other side of their own band from the selected
    one, each with the judged-week count that weighs it (F006 AC10/AC11,
    T159; the count is T157's own finding -- a one-reading judged week can
    name a dissenter, and the consumer needs to weigh it).

    Order and candidate membership are the selection's, rendered rather than
    re-derived from ``Selection.disagreed_with``. Emptiness is not the
    selection's alone: it **also depends on the served verdict**
    (``research/00`` HRV-22), so the served list is empty on a withheld
    selected dataset and on ``day_not_happened`` even where
    ``Selection.disagreed_with`` still names a dataset.

    **Empty wherever no verdict was conferred** -- ``research/00`` HRV-22
    as amended 2026-09-21 (T167, ``B-CR-002``), restated in
    ``spec/03`` §3.7.4. The predicate is one condition, ``verdict == VERDICT_UNAVAILABLE``,
    and it subsumes all **three** states in which no claim is made:

    * nothing selected -- the AC9 presentation fallback, already decided in
      ``hrv_trend.disagreed_with``'s own words: "a disagreement is with a
      verdict, and the presentation fallback confers none; naming a dissenter
      against ``hrv_unavailable`` would report a contradiction of a claim
      never made";
    * a dataset that **is** selected whose verdict is **withheld** under HRV-31
      because a returning dataset's judged week is entirely later than
      its own -- served as ``week_not_representative``. This is T125's
      returning athlete, the population F006 exists for, and it is the state
      ``B-CR-002`` found uncovered: ``withheld`` is computed per dataset
      independent of judgeability, so a selected dataset can be withheld and
      the response carried a named dissenter beside its ``hrv_unavailable``
      (``week_not_representative``);
    * a day that has not happened -- ``day_not_happened``. ``_withhold_future``
      is the one place a verdict is replaced *after* ``judge`` has spoken, and
      the selection never sees the clock, so left alone this named a dissenter
      there too (sprint-006 review iteration 1, M2, which guarded this state
      alone and is what T167 generalises).

    Only the *claim* is replaced, by ``hrv_unavailable`` with its reason.
    ``selected_dataset`` and ``selected_reason``
    are kept as computed, for ``_withhold_future``'s own stated reason:
    everything that **produced** the verdict is left alone, so the response
    keeps what ``research/00`` PRIN-12 asks a verdict to be reproduced from by
    hand (the inputs it does not serve are PRIN-12's OPEN exceptions, PRIN-24 and
    PRIN-27, owned by IDEA-102), and those two identify
    which dataset the retained ``baseline``/``band`` came from. They are
    producers, not claims. ``datasets[]`` is kept for the same reason and
    keeps the day's state legible: every dataset's own ``below`` is still
    reported, so a consumer can still see that the snapshot read the other
    side of its band -- what is not reported is that this *contradicts*
    anything, because nothing was asserted to contradict.
    """
    selection = series.selection
    if selection is None or verdict.verdict == hrv_trend.VERDICT_UNAVAILABLE:
        return []
    readings = _band_readings(selection)
    return [
        Disagreement(
            dataset=tier,
            week_days=0 if readings.get(tier) is None else readings[tier].week_days,
        )
        for tier in selection.disagreed_with
    ]


def _trend_response(
    from_: datetime.date,
    points: list[HrvPoint],
    series: hrv_trend.SingleDatasetView,
    verdict: hrv_trend.HrvVerdict,
) -> HrvTrendResponse:
    """Render the pure module's result on the contract's shape.

    ``excluded[]`` is documented as every non-contributing row inside
    ``[to-66, to]``; the module lists the rows the padded read brought in
    from before ``to-66`` (and any clock-skewed row after ``to``) as
    ``outside_windows``, and they are trimmed here so the list is exactly
    the population it claims to be. The *unclipped* window is the span, so a
    reset does not shrink it.

    **F006 (T159).** ``baseline``, ``band``, ``verdict`` and ``below_by``
    keep their names and now mean *the selected dataset's*; ``datasets[]``,
    ``selected_dataset``, ``selected_reason`` and ``disagreed_with`` are
    added beside them. ``selected_dataset`` and ``selected_reason`` are null
    together and only together -- ``Selection.selected_reason`` is derived
    from the selection rather than stored beside it, so the pair cannot come
    apart here. ``verdict`` is the one of the four that ``_withhold_future``
    may already have replaced, and the split that follows is
    ``_disagreed_with``'s: the dissent list is a claim *about* a verdict and
    is emptied wherever that verdict is ``hrv_unavailable``, while
    ``selected_dataset``, ``selected_reason`` and
    ``datasets[]`` produced the retained ``baseline``/``band`` and are kept as
    computed. On that null the presentation fallback still populates
    ``baseline``/``band``, which is what keeps this addition additive:
    nothing non-nullable before F006 became nullable (AC12), and the one
    breaking change of this sprint was T152's removal of ``off_baseline_tier``.
    """
    span_first = hrv_trend.baseline_window(series.target_date)[0]
    selection = series.selection
    selected = None if selection is None else selection.selected
    return HrvTrendResponse(
        date=series.target_date,
        from_=from_,
        timezone=series.timezone,
        points=points,
        verdict=verdict.verdict,
        unavailable_reason=verdict.unavailable_reason,
        ln_rmssd_7d_mean=verdict.ln_rmssd_7d_mean,
        below_by=verdict.below_by,
        band=_band(verdict.band),
        baseline=Baseline(
            window=series.baseline_window,
            n=verdict.baseline_n,
            tier=series.tier,
            established=verdict.established,
            reset_on=series.reset_on,
            reset_reason=series.reset_reason,
        ),
        window=series.judged_window,
        readings_in_window=verdict.readings_in_window,
        included=[
            IncludedReading(date=r.date, session_id=r.session_id, tier=r.tier, rmssd_ms=r.rmssd_ms)
            for r in series.window
        ],
        excluded=[
            ExcludedReading(date=e.date, session_id=e.session_id, reason=e.reason)
            for e in series.excluded
            if span_first <= e.date <= series.target_date
        ],
        thresholds=Thresholds(
            baseline_days=hrv_trend.BASELINE_DAYS,
            min_baseline_readings=hrv_trend.MIN_BASELINE_READINGS,
            min_window_readings=hrv_trend.MIN_WINDOW_READINGS,
            gap_reset_days=hrv_trend.GAP_RESET_DAYS,
            band_floor=hrv_trend.BAND_FLOOR,
            swc_factor=hrv_trend.SWC_FACTOR,
            recency_tolerance_days=hrv_trend.RECENCY_TOLERANCE_DAYS,
        ),
        datasets=_datasets(series),
        selected_dataset=None if selected is None else selected.tier,
        selected_reason=None if selection is None else selection.selected_reason,
        disagreed_with=_disagreed_with(series, verdict),
    )


@app.get("/metrics/hrv", response_model=HrvTrendResponse, operation_id="getHrvTrend")
def get_hrv_trend(
    from_: datetime.date | None = Query(None, alias="from"),  # noqa: B008 -- FastAPI's parameter idiom
    to: datetime.date | None = Query(None),  # noqa: B008
) -> HrvTrendResponse:
    """The resting-HRV trend verdict for local day ``to`` (F005, spec/03 §3.7)
    and the contract's per-day ``points[]`` over ``[from, to]``, on the
    UI<->engine contract's path (``operationId: getHrvTrend``).

    ``to`` defaults to the athlete's local today in the configured zone and
    ``from`` to ``to``; ``from`` after ``to`` is a 422 naming both, and so is
    a range longer than ``_HRV_MAX_RANGE_DAYS`` (T091's cap). Both are
    coerced by pydantic from ``YYYY-MM-DD`` -- never hand-parsed, for the
    reason ``create_session`` gives about ``resting_capture``: an input that
    carries the athlete's intent must never be guessed at, and a malformed
    date is a free 422. ``from`` is a Python keyword, hence the alias, which
    is what ``/openapi.json`` serialises.

    There is essentially no other error path. An empty database, a day the
    athlete has not reached and a day before any capture are all
    ``hrv_unavailable`` with a 200 -- the absence of a verdict is itself the
    answer, not a missing resource. The athlete's local today is resolved
    **once per request** and every judged day is held against it
    (``_withhold_future``): the pure module is clock-free, so this is where
    "a future date asserts no verdict" is enforced, for ``to`` and for every
    ``points[]`` day alike.

    The zone is read from the config **per request** and handed down, so the
    pure module never imports ``config`` and a changed ``athlete_timezone``
    simply re-buckets the history on the next request; nothing is stored to
    detect the change and nothing is asserted about it. The connection is
    opened and closed inline like the other routes -- there is no dependency
    injection seam for the DB here and this feature does not add one.
    """
    zone = ZoneInfo(db._load_config_cached().athlete_timezone)
    today = _today_in(zone)
    if to is None:
        to = today
    if from_ is None:
        from_ = to
    if from_ > to:
        raise HTTPException(
            422,
            f"'from' ({from_.isoformat()}) is after 'to' ({to.isoformat()}); "
            "'from' must be on or before 'to'",
        )
    if (to - from_).days > _HRV_MAX_RANGE_DAYS:
        raise HTTPException(
            422,
            f"'from' ({from_.isoformat()}) to 'to' ({to.isoformat()}) spans {(to - from_).days} days; "
            f"the range may be at most {_HRV_MAX_RANGE_DAYS} days",
        )

    start_iso, end_iso = hrv_read_range(from_, to)
    conn = db.get_connection()
    try:
        rows = db.read_hrv_rows(conn, start_iso, end_iso)
        # One scalar beside the row read, not a wider read (T096, G13): the
        # store's earliest reading tells a layoff longer than the 126 days
        # read (a reading precedes the window, none was read) from a new
        # athlete (none precedes it). The row read's bounds are unchanged.
        earliest = db.earliest_hrv_reading(conn, hrv_trend.TIER_FIDELITY)
    finally:
        conn.close()

    # The contract's series, and ``to``'s verdict from the same last pair.
    try:
        judged = _judge_days(rows, zone, from_, to, today, earliest)
    except OverflowError as exc:
        # The windows are ``date`` arithmetic back to ``d - 126``; a day
        # inside the calendar's first 126 days has no such history to look
        # into. Named as the parameters' problem, not served as a 500.
        raise HTTPException(
            422,
            f"'from' ({from_.isoformat()}) to 'to' ({to.isoformat()}) is too close to the calendar's "
            f"origin to have a {_HRV_READ_BACK_DAYS}-day history window",
        ) from exc
    points = [_point(series, verdict) for series, verdict in judged]
    series, verdict = judged[-1]
    return _trend_response(from_, points, series, verdict)


# ---------------------------------------------------------------------------
# GET /sessions/{session_id}/features (F013)
#
# Appended below the earlier routes with its own imports: this module's
# existing lines are cited by line number elsewhere and are left in place.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import session_features
from runcoach_api.schemas import SessionFeaturesResponse


@app.get(
    "/sessions/{session_id}/features",
    response_model=SessionFeaturesResponse,
    operation_id="getSessionFeatures",
    tags=["Sessions"],
)
def get_session_features(session_id: str) -> SessionFeaturesResponse:
    """The session's grade-adjusted pace, NGP and descriptors, computed on read (F013).

    ``db.read_session_feature_inputs`` reads the session's ``sport``,
    ``quality_flags``, ``context`` and the record columns the transform
    consumes, and ``metrics.session_features.compute_session_features`` builds
    the response of the F013 reference, section 8. Nothing is stored and no
    schema is touched: the connection is opened and closed inline, as
    ``get_hrv_trend`` does, and ``init_schema`` is never called here, so the
    schema and every row count are identical before and after the request.

    An unknown or deleted ``session_id`` is the 404 ``get_session`` raises,
    with the same message, so the two routes share one envelope. Every other
    case is a 200: a non-running session, or one with no records, serves every
    feature unavailable with its reason, because an all-unavailable session is
    an answer, not an error.
    """
    conn = db.get_connection()
    try:
        inputs = db.read_session_feature_inputs(conn, session_id)
    finally:
        conn.close()

    if inputs is None:
        raise HTTPException(404, f"session {session_id} not found")

    session, rows = inputs
    return SessionFeaturesResponse(**session_features.compute_session_features(session, rows))


# ---------------------------------------------------------------------------
# GET /me (F016)
#
# Appended below the earlier routes with its own imports, as the features
# route is, so the lines cited above stay in place.
# ---------------------------------------------------------------------------
from runcoach_api import profile
from runcoach_api.schemas import Athlete


def _entry(field: profile.FieldValue) -> dict:
    return {
        "value": field.value,
        "unavailable": field.reason,
        "source": field.source,
        "session_id": field.session_id,
        "recorded_at": field.recorded_at,
        "entered_value": field.entered_value,
    }


def _anchor(anchor: profile.Anchor) -> dict:
    return {
        "value": anchor.value,
        "unavailable": anchor.reason,
        "source": anchor.source,
        "session_id": anchor.session_id,
        "recorded_at": anchor.recorded_at,
        "version": anchor.version,
        "entered_value": anchor.entered_value,
    }


@app.get("/me", response_model=Athlete, operation_id="getMe", tags=["Auth & Athlete"])
def get_me() -> Athlete:
    """The athlete's profile (F016): the settings row, each field's effective value with its
    source and any entry a file shadows, and the four HR anchors.

    ``db.read_athlete`` reads all three in one snapshot. Nothing is stored and no schema is
    touched: the schema and the settings row come from ``db.init_schema``, which the app
    lifespan runs at startup, never from this read. An empty store is a 200 with every field
    and anchor unavailable, reason ``missing``.

    The one named error is a store out of step, in a store that has been through startup: no
    settings row, or an anchor version log that does not hold a served value
    (``db.read_hr_anchors``). Only a write outside the app's write paths causes either, and
    ``init_schema`` repairs both, so this is a 500 that names the cause and the repair (restart
    the API) rather than serving a version that names another value. The read does not repair
    it, because a GET does not write. A store deleted or replaced while the API runs (as
    deleting ``runcoach.db`` to rebuild it does) has no tables, and fails as on every other
    route, with a bare 500 (``sqlite3.OperationalError``) that names neither.
    """
    conn = db.get_connection()
    try:
        return _athlete(conn)
    finally:
        conn.close()


def _athlete(conn) -> Athlete:
    """``GET /me``'s body, read by ``db.read_athlete``; a store out of step is the named 500.

    Only ``db.read_athlete``'s ``ValueError`` is named; a store with no tables raises
    ``sqlite3.OperationalError``, which passes through as the bare 500 every route gives.
    """
    try:
        settings, resolved, served = db.read_athlete(conn)
    except ValueError as exc:
        raise HTTPException(
            500, f"the profile store is out of step ({exc}); restart the API, whose startup repairs it"
        ) from exc
    return Athlete(
        **settings,
        **{field: _entry(resolved[field]) for field in profile.ENTERED_FIELDS},
        anchors={field: _anchor(served[field]) for field in profile.ANCHOR_FIELDS},
    )


# ---------------------------------------------------------------------------
# PATCH /me (F016)
# ---------------------------------------------------------------------------
import math

from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from runcoach_api.schemas import AthleteProfileUpdate

_NON_FINITE_TOKENS = {math.inf: "Infinity", -math.inf: "-Infinity"}


def _json_safe(value):
    """``value`` with every non-finite float written as the JSON token that carried it, and every
    string UTF-8 cannot encode (a lone surrogate from a ``\\ud800`` escape) with the offending
    code points written as backslash escapes."""
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else _NON_FINITE_TOKENS[value]
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return value.encode("utf-8", "backslashreplace").decode("utf-8")
        return value
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


@app.exception_handler(RequestValidationError)
async def _request_validation_error(request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own 422 body (``fastapi.exception_handlers.request_validation_exception_handler``),
    except that a non-finite input is echoed as text. The request parser reads the ``NaN`` and
    ``Infinity`` tokens, so a refused one sits in the error's ``input``, and the response encoder
    refuses non-finite floats: without this a refused ``NaN`` body value was a 500, not a 422. A
    refused string holding a lone surrogate is echoed with it backslash-escaped, for the same
    reason: the encoder cannot write it as UTF-8."""
    return JSONResponse(status_code=422, content={"detail": _json_safe(jsonable_encoder(exc.errors()))})


@app.patch("/me", response_model=Athlete, operation_id="updateMe", tags=["Auth & Athlete"])
def update_me(update: AthleteProfileUpdate) -> Athlete:
    """Store the athlete's entries and settings (F016), then return ``GET /me``'s shape.

    ``AthleteProfileUpdate`` screens each value; a rejected body is a 422 that writes nothing.
    The one screen it cannot apply is the clock: a ``birth_date`` after today in
    ``athlete_timezone`` (read as ``get_hrv_trend`` reads it, through the ``_utcnow`` seam) is a
    422 here, before any write. Each profile field present writes one entered-value row through
    ``db.write_profile_entries``, null a clear, and ``display_name`` and ``units`` change the
    settings row, all in one transaction with the anchor version log. ``{}`` writes nothing.
    Ordering across fields is not checked: an entry that conflicts with another field's
    effective value is stored, and ``GET /me`` serves the anchors as ``order_conflict``.
    """
    present = update.model_fields_set
    birth_date = update.birth_date if "birth_date" in present else None
    if birth_date is not None:
        today = _today_in(ZoneInfo(db._load_config_cached().athlete_timezone))
        if datetime.date.fromisoformat(birth_date) > today:
            raise RequestValidationError(
                [
                    {
                        "type": "value_error",
                        "loc": ("body", "birth_date"),
                        "msg": f"Value error, birth_date {birth_date} is after today ({today}) in the athlete's timezone",
                        "input": birth_date,
                    }
                ]
            )
    settings = {field: getattr(update, field) for field in db.SETTINGS_FIELDS if field in present}
    if "units" in settings:
        settings["units"] = update.units.model_dump()
    values = {field: getattr(update, field) for field in profile.ENTERED_FIELDS if field in present}

    conn = db.get_connection()
    try:
        if values or settings:
            db.write_profile_entries(conn, values, settings=settings)
        return _athlete(conn)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# GET /sessions/{session_id}/load (F017)
#
# Appended below the earlier routes with its own imports, as the features and
# profile routes are, so the lines cited above stay in place.
# ---------------------------------------------------------------------------
from runcoach_api.schemas import SessionLoad


@app.get(
    "/sessions/{session_id}/load",
    response_model=SessionLoad,
    operation_id="getSessionLoad",
    tags=["Sessions"],
    responses={409: {"description": "The saved load cannot be read; POST /sessions/{id}/load/recompute replaces it"}},
)
def get_session_load(session_id: str) -> SessionLoad:
    """The session's training load, HR-TRIMP first, as its upload or last recompute saved it (F017).

    The body is the one ``db._save_session_load`` wrote in the upload's
    transaction (or a recompute last replaced), with every value used; it is
    served unchanged through ``db.read_session_load_body``, reading no anchor
    (user rulings C1-C3, 2026-10-08), so a later ``PATCH /me``, dated HR
    entry or upload that moves an anchor changes nothing here until
    ``POST /sessions/{id}/load/recompute`` replaces it, and a corrupted
    anchor version log that makes ``GET /me`` a 500 leaves this route a 200. Nothing is computed and nothing is
    written: the connection is opened and closed inline, as the features
    route does.

    An unknown ``session_id`` is the 404 ``get_session`` raises, with the same
    message, and so is a read after ``DELETE /sessions/{id}``, which removes
    the saved load with the session. A stored session with no saved load (one
    a pre-F017 server wrote to an upgraded store, until the next startup's
    fill has run) is also a 404, whose detail says so instead:
    ``session {id} has no saved load``.

    A saved load that cannot be read (text that is not JSON, JSON that is
    not an object, an object ``SessionLoad`` does not read, or JSON ``null``,
    told apart from a missing row by ``db.session_load_row_exists``) is a 409
    naming the repair: ``session {id}'s saved load cannot be read; POST
    /sessions/{id}/load/recompute replaces it``. The read writes nothing.
    """
    from pydantic import ValidationError

    unreadable = HTTPException(
        409, f"session {session_id}'s saved load cannot be read; POST /sessions/{session_id}/load/recompute replaces it"
    )
    conn = db.get_connection()
    try:
        try:
            body = db.read_session_load_body(conn, session_id)
        except (ValueError, RecursionError) as exc:  # JSONDecodeError is a ValueError; deep nesting recurses
            raise unreadable from exc
        damaged = body is None and db.session_load_row_exists(conn, session_id)
        stored = body is not None or db.session_exists(conn, session_id)
    finally:
        conn.close()

    if damaged:
        raise unreadable
    if body is None:
        missing = "has no saved load" if stored else "not found"
        raise HTTPException(404, f"session {session_id} {missing}")
    try:
        return SessionLoad(**body)
    except (TypeError, ValidationError) as exc:
        raise unreadable from exc


# ---------------------------------------------------------------------------
# GET /metrics/load (F018)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place.
# ---------------------------------------------------------------------------
import dataclasses

from runcoach_api.metrics import load_chart
from runcoach_api.schemas import LoadChart, LoadChartDay, LoadChartGap, LoadChartSeed


@app.get(
    "/metrics/load",
    response_model=LoadChart,
    operation_id="getLoadChart",
    tags=["State & Metrics"],
)
def get_load_chart(
    from_: datetime.date | None = Query(None, alias="from"),  # noqa: B008 -- FastAPI's parameter idiom
    to: datetime.date | None = Query(None),  # noqa: B008
) -> LoadChart:
    """The fitness, fatigue and form chart (F018, spec/03 section 3.5) over ``[from, to]``, on
    the contract's path (``operationId: getLoadChart``).

    The zone is read from the config per request and the athlete's local
    today resolved once, as ``get_hrv_trend`` does; both are handed to the
    pure ``metrics.load_chart``, which buckets every stored session's saved
    load (``db.read_session_load_rows``, one statement, one snapshot) into
    local days and runs the curves from the first day of history. ``from``
    and ``to`` only choose which days are returned.

    ``to`` defaults to today and ``from`` to the earlier of ``first_day`` and
    ``to``, so a ``to`` before history, or a store whose every session is
    dated after today, answers ``days`` empty rather than a 422. ``from``
    after ``to`` is a 422 naming both; ``to`` after today is a 422
    (projection belongs to the taper, spec Section 7), unlike ``/metrics/hrv``,
    which withholds future days with a 200. Both are coerced by pydantic from
    ``YYYY-MM-DD`` and never hand-parsed. There is no range cap: one athlete,
    about 365 rows a year. A store with no running session is a 200 with
    ``first_day`` and ``seed`` null and ``days`` empty. A session whose local
    date is after today is not listed until that date arrives (no projection).

    A session whose saved load row is missing (both load columns null in the
    LEFT JOIN) is the module's ``ValueError`` naming the session, served as
    a 500 with that message: a run without a load is never a 0, and a chart
    that silently omitted it would be the worse answer. Nothing is written.
    """
    zone = ZoneInfo(db._load_config_cached().athlete_timezone)
    today = _today_in(zone)
    if to is None:
        to = today
    elif to > today:
        raise HTTPException(
            422,
            f"'to' ({to.isoformat()}) is after today ({today.isoformat()}) in the athlete's timezone; "
            "the chart is not projected",
        )
    if from_ is not None and from_ > to:
        raise HTTPException(
            422,
            f"'from' ({from_.isoformat()}) is after 'to' ({to.isoformat()}); "
            "'from' must be on or before 'to'",
        )

    conn = db.get_connection()
    try:
        rows = db.read_session_load_rows(conn)
    finally:
        conn.close()

    try:
        chart = load_chart.build_chart(rows, zone, today)
    except ValueError as exc:
        raise HTTPException(500, str(exc)) from exc

    if from_ is None:
        from_ = min(chart.first_day, to) if chart.first_day is not None else to
    days = [
        LoadChartDay.model_validate(dataclasses.asdict(day)) for day in chart.days if from_ <= day.date <= to
    ]
    seed = None if chart.seed is None else LoadChartSeed.model_validate(dataclasses.asdict(chart.seed))
    # The gaps list the whole history up to today, unfiltered by from/to (IDEA-143).
    gaps = [LoadChartGap.model_validate(dataclasses.asdict(gap)) for gap in chart.gaps]
    return LoadChart(timezone=zone.key, today=today, first_day=chart.first_day, seed=seed, gaps=gaps, days=days)


# ---------------------------------------------------------------------------
# GET /sessions (F019)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import session_list
from runcoach_api.schemas import SessionPage, SessionSummary


@app.get("/sessions", response_model=SessionPage, operation_id="listSessions", tags=["Sessions"])
def list_sessions(
    since: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    include_nights: bool = Query(False),
    on: str | None = Query(None),
) -> SessionPage:
    """The stored sessions, newest first, keyset-paged (F019), on the contract's path
    (``operationId: listSessions``).

    Nights (``activity_tag`` ``overnight_hrv``) are left out unless
    ``include_nights`` is true (F028 AC6); a value that is not a boolean is
    pydantic's 422. The filter sits in the query, so the order and the paging
    are those of the store without the nights.

    ``db.read_session_page`` reads one page of ``limit`` rows plus one, ordered
    by ``start_time`` descending then ``session_id`` descending, after the row
    ``since`` names; ``metrics.session_list.page`` drops the extra row and
    builds ``next_cursor`` from the last served one, null on the last page.
    ``limit`` outside 1..200, or not an integer, is pydantic's 422. A ``since``
    that ``session_list.decode_cursor`` refuses is a ``RequestValidationError``
    with ``loc ("query", "since")``, as ``update_me`` raises its clock check,
    so the body is FastAPI's default ``{detail: [...]}``.

    ``on`` (F042 AC7), a ``YYYY-MM-DD``, keeps only the sessions whose start
    falls on that day in ``athlete_timezone``, read from the config per
    request: ``session_list.local_day_bounds`` gives the UTC bounds of
    ``[local midnight, next local midnight)``, DST-correct through
    ``zoneinfo``, and the page query filters on them beside ``since`` and
    ``include_nights``, so ``limit`` and the cursor page that day's rows. A
    value it refuses is a ``RequestValidationError`` at ``("query", "on")``,
    raised as the ``since`` check is. Without ``on`` the zone is not read.

    Each running row's three numbers are ``segments.recorded_totals`` over
    the ``(t, distance)`` records ``db.read_session_totals_rows`` reads
    through the ``records (session_id, t)`` index; a row of any other sport
    reads no records. Only that per-row computation is wrapped: any exception
    in it serves the row with its three numbers null (user ruling 2026-10-09),
    and never the page as an error. The session query itself is not wrapped:
    a store whose ``sessions`` table lacks the ``name`` column (startup not
    run since it was added) is the named 500 ``get_me`` serves; a store with
    no tables, or a row whose stored ``context`` or ``quality_flags`` does
    not decode, is the bare 500 every route gives, since a restart repairs
    neither. Nothing is written.
    """
    before = None
    if since is not None:
        try:
            before = session_list.decode_cursor(since)
        except ValueError as exc:
            raise RequestValidationError(
                [{"type": "value_error", "loc": ("query", "since"), "msg": f"Value error, {exc}", "input": since}]
            ) from exc
    day = None
    if on is not None:
        try:
            day = session_list.local_day_bounds(on, ZoneInfo(db._load_config_cached().athlete_timezone))
        except ValueError as exc:
            raise RequestValidationError(
                [{"type": "value_error", "loc": ("query", "on"), "msg": f"Value error, {exc}", "input": on}]
            ) from exc

    conn = db.get_connection()
    try:
        try:
            rows = db.read_session_page(conn, limit=limit, before=before, include_nights=include_nights, day=day)
        except db.SessionStoreOutOfStepError as exc:
            raise HTTPException(
                500, f"the session store is out of step ({exc}); restart the API, whose startup repairs it"
            ) from exc
        served, next_cursor = session_list.page(rows, limit)
        items = [SessionSummary(**session_list.summary_row(row, _summary_numbers(conn, row))) for row in served]
    finally:
        conn.close()
    return SessionPage(items=items, next_cursor=next_cursor)


def _summary_numbers(conn, row: dict) -> dict[str, float | None]:
    """The three numbers of one listed session, or three nulls.

    A session not stored as running reads no records. For a running one the
    records read and the totals are the AC5 seam: whatever they raise, the row
    lists with blanks rather than failing the page.
    """
    if row["sport"] != session_features.RUNNING:
        return dict(session_list.NO_NUMBERS)
    try:
        T, D = session_list.recorded_totals(db.read_session_totals_rows(conn, row["session_id"]))
    except Exception:  # noqa: BLE001 -- the ruling: a row that cannot be computed lists blank
        return dict(session_list.NO_NUMBERS)
    return session_list.summary_numbers(T, D)


# ---------------------------------------------------------------------------
# /me/hr-history (F021)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place.
# ---------------------------------------------------------------------------
from runcoach_api.schemas import HrHistoryEntry, HrHistoryEntryCreate


@app.post(
    "/me/hr-history",
    response_model=HrHistoryEntry,
    status_code=201,
    operation_id="addHrHistoryEntry",
    tags=["Auth & Athlete"],
    responses={200: {"model": HrHistoryEntry, "description": "The entry for that field and date, replaced"}},
)
def add_hr_history_entry(entry: HrHistoryEntryCreate, response: Response) -> HrHistoryEntry:
    """Store one dated HR setting (F021 AC1): 201 with the new entry, or 200 when an entry for the same
    field and date existed, whose value is replaced and whose ``entry_id`` is kept.

    ``HrHistoryEntryCreate`` screens the body; the one screen it cannot apply is the clock: an
    ``effective_from`` after today in ``athlete_timezone`` (read through the ``_utcnow`` seam, as
    ``update_me`` reads it) is a 422 here, before any write. Nothing here touches the anchor version
    log: an entry changes neither ``GET /me`` nor an anchor.
    """
    today = _today_in(ZoneInfo(db._load_config_cached().athlete_timezone))
    if datetime.date.fromisoformat(entry.effective_from) > today:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("body", "effective_from"),
                    "msg": f"Value error, effective_from {entry.effective_from} is after today ({today}) in the athlete's timezone",
                    "input": entry.effective_from,
                }
            ]
        )
    conn = db.get_connection()
    try:
        stored, created = db.write_hr_history_entry(conn, entry.field, entry.value, entry.effective_from)
    finally:
        conn.close()
    if not created:
        response.status_code = 200
    return HrHistoryEntry(**stored)


@app.get(
    "/me/hr-history",
    response_model=list[HrHistoryEntry],
    operation_id="listHrHistory",
    tags=["Auth & Athlete"],
)
def list_hr_history() -> list[HrHistoryEntry]:
    """Every dated HR entry, by field, then effective date (``db.read_hr_history``). Nothing is written."""
    conn = db.get_connection()
    try:
        return [HrHistoryEntry(**entry) for entry in db.read_hr_history(conn)]
    finally:
        conn.close()


@app.delete(
    "/me/hr-history/{entry_id}",
    status_code=204,
    response_class=Response,
    operation_id="deleteHrHistoryEntry",
    tags=["Auth & Athlete"],
    responses={404: {"description": "No dated HR entry has that entry_id"}},
)
def delete_hr_history_entry(entry_id: int) -> Response:
    """Remove one dated HR entry (204); an unknown ``entry_id`` is a 404. A saved load that cited
    the entry keeps the value it recorded."""
    conn = db.get_connection()
    try:
        removed = -(2**63) <= entry_id < 2**63 and db.delete_hr_history_entry(conn, entry_id)  # no row has an id past int64
    finally:
        conn.close()
    if not removed:
        raise HTTPException(404, f"hr history entry {entry_id} not found")
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# /imports (F020)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place. Every SQL statement
# lives in imports.job; the routes check the request, place the archive and
# start the worker.
# ---------------------------------------------------------------------------
import zipfile

from runcoach_api.imports import job as import_job
from runcoach_api.schemas import Import, ImportPage

#: The archive part is copied into the job's temp dir in reads of this size,
#: counting bytes, so a body that passes the middleware without a declared
#: length is still refused at IMPORT_MAX_BYTES.
IMPORT_COPY_CHUNK_BYTES = 1024 * 1024


def _copy_archive(source, target) -> int:
    """Copy the uploaded part to ``target``, counting bytes; 413 past ``IMPORT_MAX_BYTES``.

    The cap is read when the request arrives (tests lower it). A read that
    would take the count past the cap is refused before it is written, so the
    copy never holds more than the cap; the caller removes what was written.
    This bounds the copy only: the request body the server spooled before the
    route ran is not bounded here.
    """
    limit = IMPORT_MAX_BYTES
    written = 0
    with target.open("wb") as out:
        while chunk := source.read(IMPORT_COPY_CHUNK_BYTES):
            written += len(chunk)
            if written > limit:
                raise HTTPException(413, f"upload exceeds {limit} byte limit")
            out.write(chunk)
    return written


def _check_zip(path) -> None:
    """400 unless ``path`` opens as a zip. Decided by content, never by the file name: a directory
    upload is named after the directory and carries no ``.zip``."""
    try:
        with zipfile.ZipFile(path):
            pass
    except (zipfile.BadZipFile, EOFError, ValueError, NotImplementedError) as exc:
        # ValueError covers a UTF-8-flagged entry name that does not decode (UnicodeDecodeError).
        # OSError is not caught: zipfile reports malformed input as BadZipFile, so an OSError is
        # a fault reading the server's own copy, and the caller answers it 500.
        raise HTTPException(400, f"not a zip archive: {type(exc).__name__}: {exc}") from exc


@app.post(
    "/imports",
    response_model=Import,
    status_code=202,
    operation_id="startImport",
    tags=["Sessions"],
    responses={
        400: {"description": "The upload does not open as a zip archive (a zero-byte upload included)"},
        409: {"description": "An import is queued, scanning or running; the detail names its import_id"},
        413: {"description": "The archive exceeds the 1 GiB limit"},
        500: {
            "description": "The archive could not be stored (disk full, unwritable data dir, the "
            "stored copy unreadable), or the worker could not start; the detail names the cause"
        },
    },
)
def start_import(file: UploadFile = File(...)) -> Import:  # noqa: B008 -- FastAPI's parameter idiom
    """Start an import of a Garmin export archive, any zip of FIT files (F020 reference section 2.1),
    or a Strava bulk export (F030 reference section 2.1).

    The checks run in the reference's order: the middleware refuses a declared
    length over ``IMPORT_MAX_BYTES``; an active job is a 409 naming it (the
    check and the new row are one ``BEGIN IMMEDIATE`` transaction in
    ``import_job.create_job``); the part is copied to the job's temp dir,
    counting bytes, 413 past the cap; a copy that does not open as a zip is a
    400. Any refusal, and a failure to write the copy or read it back (a 500
    naming the cause), removes the row and the temp dir. The copy is then
    recognised from its entry names alone (``import_job.strava_prefix``:
    ``activities.csv`` at the root or in the one top-level folder) and the
    job's ``source`` written, ``strava`` or ``garmin``, so the 202 body names
    it. Then the worker starts with the
    data dir, ``resting_hrv_profile_names`` and ``athlete_timezone`` read here,
    once, and the response is the job as it was before the worker ran:
    ``queued``, with ``files`` empty. A worker that cannot start is a 500
    naming the cause, and the row and the temp dir are removed, so the next
    import is not refused as active.

    A Garmin archive's all-day (monitoring) files are held by the scan and
    read after the last activity, each for the day's resting heart rate as the
    watch wrote it: ``progress.monitoring_files_total`` is the number held,
    known when the scan ends, and ``progress.monitoring_files_processed`` the
    number read so far. ``counts.resting_hr`` counts the files that gave a
    reading and what became of each day's reading (stored, updated or
    unchanged). A monitoring file with no usable reading is counted under
    ``counts.non_activity``; one that cannot be read or stored is one
    ``failed`` row after the activities' rows. Monitoring files in or below a
    folder of another profile are counted under ``counts.non_activity`` and
    are not read for a reading. Another profile's monitoring files are told
    apart only by their folder in the export, so the whole export is imported,
    not an archive taken out of it. A Strava archive reads no monitoring file.
    """
    config = db._load_config_cached()
    data_dir = config.data_dir
    archive_name = file.filename or import_job.ARCHIVE_FILENAME
    conn = db.get_connection(data_dir)
    try:
        try:
            import_id = import_job.create_job(conn, archive_name, None)
        except import_job.ImportActive as exc:
            raise HTTPException(
                409,
                f"import {exc.import_id} is active; one import runs at a time (if it never finishes, "
                "restart the API, whose startup marks it interrupted)",
            ) from exc
        try:
            target = import_job.archive_path(data_dir, import_id)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                archive_bytes = _copy_archive(file.file, target)
                _check_zip(target)
            except OSError as exc:
                raise HTTPException(
                    500, f"the archive could not be stored: {type(exc).__name__}: {exc}"
                ) from exc
            import_job.set_archive_bytes(conn, import_id, archive_bytes)
            strava = import_job.strava_prefix(target) is not None
            import_job.set_source(conn, import_id, "strava" if strava else "garmin")
            body = import_job.read_import(conn, import_id)
        except BaseException:
            import_job.discard_job(conn, data_dir, import_id)
            raise
    finally:
        conn.close()
    try:
        import_job.start_worker(
            import_id, data_dir, list(config.resting_hrv_profile_names), ZoneInfo(config.athlete_timezone)
        )
    except Exception as exc:
        # A job no worker runs would hold the one active slot until the next startup.
        conn = db.get_connection(data_dir)
        try:
            import_job.discard_job(conn, data_dir, import_id)
        finally:
            conn.close()
        raise HTTPException(500, f"the import could not be started: {type(exc).__name__}: {exc}") from exc
    return Import.model_validate(body)


@app.get(
    "/imports",
    response_model=ImportPage,
    operation_id="listImports",
    tags=["Sessions"],
    response_model_exclude={"items": {"__all__": {"files"}}},
)
def list_imports() -> ImportPage:
    """Every import job, newest first, without ``files``. Nothing is written.

    Each item's ``progress`` carries the monitoring files the job held and has
    read (``monitoring_files_total``, ``monitoring_files_processed``) and its
    ``counts.resting_hr`` what they did to the daily resting heart rate rows;
    a job stored before these existed serves 0 for each. Monitoring files in
    or below a folder of another profile are counted under
    ``counts.non_activity`` and are not read for a reading. Another profile's
    monitoring files are told apart only by their folder in the export, so
    the whole export is imported, not an archive taken out of it.
    """
    conn = db.get_connection()
    try:
        rows = import_job.list_imports(conn)
    finally:
        conn.close()
    return ImportPage(items=[Import.model_validate(row) for row in rows])


@app.get(
    "/imports/{import_id}",
    response_model=Import,
    operation_id="getImport",
    tags=["Sessions"],
    responses={404: {"description": "No import has that import_id"}},
)
def get_import(import_id: str) -> Import:
    """One import job with its ``files`` rows in processing order; 404 for an unknown id.

    While the job runs, ``progress.activities_processed`` rises to
    ``activities_total`` first; then ``progress.monitoring_files_processed``
    rises to ``monitoring_files_total`` as the held monitoring files are read
    for the day's resting heart rate. ``counts.resting_hr`` counts the files
    that gave a reading and the days stored, updated and unchanged. A
    monitoring file that cannot be read or stored is one ``failed`` row after
    the activities' rows; one with no usable reading has no row. Monitoring
    files in or below a folder of another profile are counted under
    ``counts.non_activity`` and are not read for a reading. Another profile's
    monitoring files are told apart only by their folder in the export, so
    the whole export is imported, not an archive taken out of it.
    """
    conn = db.get_connection()
    try:
        body = import_job.read_import(conn, import_id)
    finally:
        conn.close()
    if body is None:
        raise HTTPException(404, f"import {import_id} not found")
    return Import.model_validate(body)


# ---------------------------------------------------------------------------
# GET /strava-activities/{activity_id} (F030)
# ---------------------------------------------------------------------------
from runcoach_api.schemas import StravaActivity

#: SQLite's integer range: an id outside it names no row and is never bound.
_SQLITE_INTEGER_RANGE = range(-(2**63), 2**63)


@app.get(
    "/strava-activities/{activity_id}",
    response_model=StravaActivity,
    operation_id="getStravaActivity",
    tags=["Sessions"],
    responses={404: {"description": 'No row has that Activity ID: `{"detail": "no_strava_activity"}`.'}},
)
def get_strava_activity(activity_id: int) -> StravaActivity:
    """One Strava archive row with every column, whatever its outcome or link; 404
    ``{"detail": "no_strava_activity"}`` for an Activity ID no row has. Nothing is written."""
    row = None
    if activity_id in _SQLITE_INTEGER_RANGE:
        conn = db.get_connection()
        try:
            row = db.read_strava_row(conn, activity_id)
        finally:
            conn.close()
    if row is None:
        raise HTTPException(404, "no_strava_activity")
    return StravaActivity.model_validate(row)


# ---------------------------------------------------------------------------
# POST /sessions/{session_id}/load/recompute (F021)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place.
# ---------------------------------------------------------------------------
import json

from pydantic import ValidationError

from runcoach_api.schemas import SessionLoadRecompute


def _load_changed(old_body: dict | None, new_body: SessionLoad) -> bool:
    """Whether the new body differs from the old in any field, the old read through ``SessionLoad``
    so the dated-entry input keys it lacks take their defaults. No old body, or one that does not
    read as a load, is a change."""
    if old_body is None:
        return True
    try:
        old = SessionLoad(**old_body)
    except (ValidationError, TypeError):
        return True
    return old.model_dump(mode="json") != new_body.model_dump(mode="json")


@app.post(
    "/sessions/{session_id}/load/recompute",
    response_model=SessionLoadRecompute,
    operation_id="recomputeSessionLoad",
    tags=["Sessions"],
    responses={
        404: {"description": "No stored session has that session_id"},
        500: {"description": "The anchor version log is out of step; the detail names the cause and the repair"},
    },
)
def recompute_session_load(session_id: str) -> SessionLoadRecompute:
    """Recompute the session's saved load with the current files, dated entries and anchors (F021
    AC5), replace it, and return it with ``changed``.

    ``db.recompute_session_load`` computes and writes in one transaction, under the run-date lookup
    a save uses; a non-running session is computed as an upload computes it, and a session with no
    saved load gets one. 200 in every case, with the ``SessionLoad`` fields at the top level.
    ``changed`` compares the new body with the old read through ``SessionLoad``, so a body saved
    before dated entries existed differs only where a value does. An unknown ``session_id`` is the
    404 ``get_session`` raises, writing nothing. An anchor version log out of step is the named 500
    ``GET /me`` serves, writing nothing. A saved load is replaced here and by a Strava import's
    reconcile (``db.reconcile_strava_load``), both through ``db.recompute_session_load``.
    The response is built inside the transaction, before the write, so a computed body that does
    not read as a ``SessionLoad`` is a 500 that writes nothing.
    """
    zone = ZoneInfo(db._load_config_cached().athlete_timezone)
    built: list[SessionLoadRecompute] = []

    def build(old_body: dict | None, new_body: dict) -> None:
        body = SessionLoad(**json.loads(json.dumps(new_body)))
        built.append(SessionLoadRecompute(**body.model_dump(), changed=_load_changed(old_body, body)))

    conn = db.get_connection()
    try:
        result = db.recompute_session_load(conn, session_id, zone=zone, build=build)
    except db.AnchorLogOutOfStepError as exc:
        raise HTTPException(
            500, f"the profile store is out of step ({exc}); restart the API, whose startup repairs it"
        ) from exc
    finally:
        conn.close()
    if result is None:
        raise HTTPException(404, f"session {session_id} not found")
    return built[0]


# ---------------------------------------------------------------------------
# PUT /race-tags (F023)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place. The matching rule
# lives in race_tags; db.apply_race_tags reads and writes in one transaction.
# ---------------------------------------------------------------------------
from runcoach_api import race_tags
from runcoach_api.schemas import RaceTagCounts, RaceTagsResult, RaceTagsUpdate


@app.put("/race-tags", response_model=RaceTagsResult, operation_id="setRaceTags", tags=["Sessions"])
def set_race_tags(update: RaceTagsUpdate) -> RaceTagsResult:
    """Carry Connect's race marks onto stored runs (F023 AC1): one outcome per item, in request
    order, and every outcome's count.

    ``RaceTagsUpdate`` screens the whole body before anything is read, so a 422 writes nothing.
    ``db.apply_race_tag_decisions`` matches each item to the stored running sessions at its start
    second, confirms by distance and duration within 1 %, and writes only ``activity_tag``, in one
    transaction, by the F026 reference section 2 table. Re-sending the same items is idempotent:
    what was tagged, cleared or retagged is then ``unchanged``.

    Each item is handed over with ``tag`` set to the tag it asks for (``RaceTagItem.wanted``),
    never as ``model_dump()``: a sparse item's dump carries both keys, and a race-only item would
    read as ``tag: None``, a clear.
    """
    items = [
        {
            "connect_activity_id": item.connect_activity_id,
            "start_time": item.start_time,
            "distance_m": item.distance_m,
            "duration_s": item.duration_s,
            "tag": item.wanted(),
        }
        for item in update.items
    ]
    conn = db.get_connection()
    try:
        decisions = db.apply_race_tag_decisions(conn, items)
    finally:
        conn.close()
    return RaceTagsResult(
        items=[decision.as_dict() for decision in decisions],
        counts=RaceTagCounts(**race_tags.counts(decisions)),
    )


# ---------------------------------------------------------------------------
# GET /state (F024)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place. The estimator lives
# in metrics.threshold_pace; db.read_threshold_effort_rows reads its rows.
# ---------------------------------------------------------------------------
import functools
import re
from collections.abc import Callable

from runcoach_api.metrics import riegel_b, threshold_pace
from runcoach_api.schemas import RiegelDeterminant, StateModel, ThresholdDeterminant

_AS_OF_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_AS_OF_DATE_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T.+")
ESTIMATE_NOT_FINITE = "estimate_not_finite"


def parse_as_of(value: str | None, zone: ZoneInfo, now: datetime.datetime) -> datetime.datetime:
    """The instant ``GET /state`` estimates at, in UTC (F024 reference section 5); pure.

    ``None`` is ``now``. A ``YYYY-MM-DD`` date is compared with today in ``zone`` first, before
    any day arithmetic, so a date after today (``9999-12-31`` included) raises; otherwise it
    means the last instant (one microsecond) before the next local midnight, clamped to
    ``now``, so today's date is accepted. Any other value must be an extended-form ISO 8601
    date-time (``YYYY-MM-DDT...``) with a zone, at or before ``now``. A basic or week-form date
    (``20261014``, ``2026-W42-3``), a naive or future date-time, an instant outside the
    calendar in UTC and anything unparseable raise ``ValueError``.
    """
    if value is None:
        return now
    try:
        if _AS_OF_DATE.fullmatch(value):
            day = datetime.date.fromisoformat(value)
            today = now.astimezone(zone).date()
            if day > today:
                raise ValueError(f"the date {value} is after today ({today.isoformat()}) in {zone.key}")
            midnight = datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time.min, tzinfo=zone)
            return min(midnight - datetime.timedelta(microseconds=1), now).astimezone(datetime.UTC)
        if not _AS_OF_DATE_TIME.fullmatch(value):
            raise ValueError(f"{value!r} is neither a YYYY-MM-DD date nor an ISO 8601 date-time with a zone")
        instant = datetime.datetime.fromisoformat(value)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError(f"{value!r} has no zone; an instant needs one")
        instant = instant.astimezone(datetime.UTC)
    except OverflowError as exc:
        raise ValueError(f"{value!r} is outside the calendar in UTC") from exc
    if instant > now:
        raise ValueError(f"{value!r} is after now ({now.isoformat()}); the estimate is not projected")
    return instant


def _query_as_of(as_of: str | None, zone: ZoneInfo, now: datetime.datetime) -> datetime.datetime:
    """``parse_as_of`` for a route's ``as_of`` query parameter: every route that takes one parses
    it here, so a value it refuses is the same ``RequestValidationError`` on ``("query", "as_of")``
    everywhere, as ``list_sessions`` raises its cursor check."""
    try:
        return parse_as_of(as_of, zone, now)
    except ValueError as exc:
        raise RequestValidationError(
            [{"type": "value_error", "loc": ("query", "as_of"), "msg": f"Value error, {exc}", "input": as_of}]
        ) from exc


_RACE_EFFORT_FIELDS = (
    "session_id",
    "start_time",
    "kind",
    "duration_s",
    "gap_pace_s_per_km",
    "held_pace_s_per_km",
    "gap_coverage",
    "gps_degraded_fraction",
    "gain",
)


def _threshold_determinant(
    result: threshold_pace.ThresholdPace,
    unreadable: list[dict],
    b: tuple[float, str, str | None],
) -> ThresholdDeterminant:
    """The ``functional_threshold_pace`` entry: the estimator's result, with the races and workouts
    the reader could not read merged into ``excluded`` (those at or before ``as_of``, in start-time
    order), each exclusion with its ``kind``, ``admitted_by`` and ``workout_name`` as the reader
    decided them. ``efforts`` are races only, each with its race fields (``_RACE_EFFORT_FIELDS``:
    its pace as run and its 60-minute ``held_pace_s_per_km``); every qualified workout is in
    ``confirmations`` and those of the last ``WORKOUT_CHECK_DAYS`` in ``workout_check`` (F043
    reference sections 3 and 4). ``b`` is ``threshold_pace.choose_b``'s ``(b, b_source,
    b_fallback_reason)`` the estimate was converted with, served also when it is unavailable.

    An estimate with a non-finite published number (a finite but absurd GAP pace overflows the
    interval) is served as ``estimate_not_finite`` with ``estimate`` and ``error`` null, never as a value JSON
    cannot carry; ``efforts`` (with GAP pace and gain) and ``parameters`` stay, so the race can be found."""
    b_used, b_source, b_fallback_reason = b
    excluded = [dataclasses.asdict(e) for e in result.excluded]
    for row in unreadable:
        start = datetime.datetime.fromisoformat(row["start_time"])
        if start <= result.as_of:
            excluded.append({**row, "start_time": start})
    excluded.sort(key=lambda e: (e["start_time"], e["session_id"]))

    numbers = (result.value, result.interval_low, result.interval_high, result.error)
    unavailable = result.unavailable
    if unavailable is None and not all(math.isfinite(n) for n in numbers):
        unavailable = ESTIMATE_NOT_FINITE
    estimate = None
    if unavailable is None:
        estimate = {
            "value": result.value,
            "unit": "s/km",
            "interval": {"low": result.interval_low, "high": result.interval_high},
            "confidence": result.confidence,
            "provisional": False,
        }
    return ThresholdDeterminant(
        name="functional_threshold_pace",
        estimate=estimate,
        unavailable=unavailable,
        trend={"direction": "unknown", "rate": None},
        error=None if unavailable else result.error,
        short_races_only=False if unavailable else result.short_races_only,
        b_used=b_used,
        b_source=b_source,
        b_fallback_reason=b_fallback_reason,
        confidence_capped=False if unavailable else result.confidence_capped,
        confidence_from_error=None if unavailable else result.confidence_from_error,
        efforts=[{key: getattr(effort, key) for key in _RACE_EFFORT_FIELDS} for effort in result.efforts],
        excluded=excluded,
        confirmations=[dataclasses.asdict(confirmation) for confirmation in result.confirmations],
        workout_check=[dataclasses.asdict(check) for check in result.workout_check],
        parameters=dict(result.parameters),
    )


def _riegel_fitness(chart: load_chart.LoadChart) -> Callable[[datetime.date], tuple]:
    """The fitness lookup ``riegel_b`` reads (F029 reference section 2 row 5): for a race's local
    date, the chart's CTL on the day before and on the day ``FITNESS_LOOKBACK_DAYS + 1`` days before
    it, with the day-before day's ``provisional`` and ``after_gap``. A day the chart does not hold
    (before its ``first_day``) is null. The race day itself is never read: its CTL includes the
    race's own load."""
    days = {day.date: day for day in chart.days}
    earlier_offset = datetime.timedelta(days=riegel_b.FITNESS_LOOKBACK_DAYS + 1)

    def lookup(race_date: datetime.date) -> tuple:
        before = days.get(race_date - datetime.timedelta(days=1))
        earlier = days.get(race_date - earlier_offset)
        return (
            None if before is None else before.ctl,
            None if earlier is None else earlier.ctl,
            None if before is None else before.provisional,
            None if before is None else before.after_gap,
        )

    return lookup


def _finite_or_none(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _riegel_determinant(result: riegel_b.RiegelEstimate) -> RiegelDeterminant:
    """The ``riegel_exponent`` entry: the estimator's result as served. A GAP-equivalent distance
    that is not finite (the estimate is then ``estimate_not_finite``) is served null, never as a
    value JSON cannot carry, and so are b, the interval ends, the error and t, here rather than by
    pydantic's serialiser alone (the estimator already withholds them when any is not finite);
    each exclusion carries its session, start, reason and the three fitness figures."""
    estimate = None
    if result.unavailable is None:
        estimate = {
            "value": _finite_or_none(result.value),
            "unit": "1",
            "interval": {
                "low": _finite_or_none(result.interval_low),
                "high": _finite_or_none(result.interval_high),
            },
            "confidence": result.confidence,
            "provisional": result.provisional,
        }
    efforts = [
        {**dataclasses.asdict(effort), "gap_equivalent_m": _finite_or_none(effort.gap_equivalent_m)}
        for effort in result.efforts
    ]
    excluded = [
        {
            "session_id": e.session_id,
            "start_time": e.start_time,
            "reason": e.reason,
            "fitness_before": e.fitness_before,
            "fitness_earlier": e.fitness_earlier,
            "fitness_drop": e.fitness_drop,
        }
        for e in result.excluded
    ]
    return RiegelDeterminant(
        name="riegel_exponent",
        estimate=estimate,
        unavailable=result.unavailable,
        trend={"direction": "unknown", "rate": None},
        error=_finite_or_none(result.error),
        t_multiplier=_finite_or_none(result.t_multiplier),
        population_default=result.population_default,
        below_one=result.below_one,
        efforts=efforts,
        excluded=excluded,
        parameters=dict(result.parameters),
    )


@app.get(
    "/state",
    response_model=StateModel,
    operation_id="getState",
    tags=["State & Metrics"],
    responses={500: {"description": "The load chart could not be built; the detail is the chart's message"}},
)
def get_state(as_of: str | None = Query(None)) -> StateModel:
    """The determinant profile at ``as_of`` (F024, F026, F027, F029, F033, F043): threshold pace from
    the tagged races converted to a 60-minute pace, confirmed by the threshold workouts' counted work
    reps, with its 80 % interval and
    confidence, then the endurance exponent b from the tagged races, then critical speed and D'
    from the best stretches of the run history, on the contract's path (``operationId: getState``).

    The zone and the workout names are read per request from the config cached at startup, so a
    changed list needs a restart. ``parse_as_of`` reads
    ``as_of`` against the ``_utcnow`` seam; a value it refuses is a ``RequestValidationError`` on
    ``("query", "as_of")``, as ``list_sessions`` raises its cursor check.
    ``db.read_threshold_effort_rows`` reads the tagged races (records only for those in the
    duration band) and the workouts admitted by their ``threshold_workout`` tag or by a step's
    workout name listed in the config's ``threshold_workout_names`` (F027 reference section 2;
    records only for those past orders 1 to 5 of the F027 reference section 4), each row with
    its ``kind``, ``admitted_by`` and ``workout_name``, and ``metrics.threshold_pace.estimate``
    replays them to the instant, recomputed on every request. A race or workout whose summary,
    quality flags, feature inputs or laps do not read is excluded with its reason
    (``summary_unreadable``, ``quality_flags_unreadable``, ``features_unavailable``,
    ``laps_unreadable``) rather than failing the read. A stored ``start_time`` is trusted, as the
    ingest writes it with its offset; a naive or unparseable one, which only a write from outside
    the API could leave, fails the read. ``readiness`` and ``gap_to_goal`` are null. Nothing is
    written.

    The clock is read once: ``instant`` and the athlete's local today both come from that one
    value. ``db.read_state_inputs`` reads the loads, the threshold rows and the Riegel rows as one
    snapshot; its factory builds the load chart (``load_chart.build_chart``, as ``GET
    /metrics/load`` does) on every request, tagged races or none, and a chart that cannot be built
    (a session with no saved load row, a naive or unparseable stored ``start_time`` on any session)
    is a 500 with the chart's message, which withholds threshold pace too. The Riegel predicate,
    bound to the instant, the chart's fitness lookup and the zone, decides which races' F013
    features are read (each at most once per request, shared with the threshold read).
    ``metrics.riegel_b.estimate`` then screens and fits the races (F029 reference sections 2 and
    3), and the entries are served threshold first, then b. Threshold pace is computed after b, with
    one b per read (F043 reference section 2 item 3): ``threshold_pace.choose_b`` takes the
    ``riegel_b.RiegelEstimate`` this read serves as ``riegel_exponent`` and gives today's fitted b,
    or 1.06 with the first fallback reason, and every race is converted to its 60-minute pace with
    it; the entry serves the b fields also when the estimate is unavailable.

    Critical speed (F033) comes third. Its predicate (``critical_speed.needs_records``, bound to
    the instant and the zone) decides, from the stored values alone, which sessions of the 90 days
    at or before the instant have their records read in the same snapshot; it never raises, since
    an exception there would fail the whole response. ``critical_speed.estimate`` then screens the
    rows and fits CS and D' over each candidate run's best GAP stretches, recomputed on every
    request (F033 reference sections 2 to 4), and ``_cs_determinant`` serves the result with D'
    inside the entry. The goal routes do not read it.

    Running economy (F039) comes fourth. The same snapshot reads the running sessions starting in
    the local weeks W-25 .. W0 up to the instant with their saved per-run response rows
    (``_state_response_window``), and ``_economy_determinant`` reads W-13 .. W0 of them at the
    fixed band; a saved row it cannot read makes that entry alone ``rows_unreadable``.

    Durability (F040) comes fifth, from the same rows: ``_durability_determinant`` hands all of
    W-25 .. W0, with each run's live race tag, timer and summary duration, to the pure
    ``metrics.durability`` module.
    """
    config = db._load_config_cached()
    zone = ZoneInfo(config.athlete_timezone)
    now = _utcnow()
    instant = _query_as_of(as_of, zone, now)
    today = now.astimezone(zone).date()

    conn = db.get_connection()
    try:
        at = _riegel_at(
            conn,
            instant,
            zone,
            today,
            cs_needs_records=_cs_needs_records(instant, zone),
            response_window=_state_response_window(instant, zone),
        )
    finally:
        conn.close()

    # One b per read (F043 R7, R8): the riegel entry served below converts every race.
    b = threshold_pace.choose_b(at.estimate)
    result = threshold_pace.estimate(at.threshold_rows, instant, b[0])
    return StateModel(
        as_of=result.as_of,
        timezone=zone.key,
        determinants=[
            _threshold_determinant(result, at.threshold_unreadable, b),
            _riegel_determinant(at.estimate),
            _cs_determinant(critical_speed.estimate(at.cs_rows, instant, zone)),
            _economy_determinant(at.response_rows, instant, zone),
            _durability_determinant(at.response_rows, instant, zone),
        ],
        readiness=None,
        gap_to_goal=None,
    )


# ---------------------------------------------------------------------------
# PUT /sessions/{session_id}/laps (F025)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place. The decode is
# ingest's (pipeline.read_laps); db.attach_session_laps writes in one
# BEGIN IMMEDIATE transaction.
# ---------------------------------------------------------------------------
from runcoach_api.ingestion import pipeline as ingest_pipeline
from runcoach_api.schemas import SessionLapsAttached


@app.put(
    "/sessions/{session_id}/laps",
    response_model=SessionLapsAttached,
    operation_id="attachSessionLaps",
    tags=["Sessions"],
    responses={
        400: {"description": "A file POST /sessions refuses with 400; the detail is the one it gives"},
        404: {"description": "No stored session has that session_id; the file is not decoded"},
        409: {"description": "The file is another session's; the detail names both ids and both start instants"},
        413: {"description": "The file exceeds the upload limit or a decode ceiling, as POST /sessions answers"},
    },
)
def attach_session_laps(
    session_id: str,
    file: UploadFile = File(...),  # noqa: B008 -- FastAPI's parameter idiom
) -> SessionLapsAttached:
    """Read a stored run's laps and workout steps from its original file (F025 reference section 4).

    In order: an unknown ``session_id`` is a 404, before the file is read or decoded; a file over
    ``MAX_UPLOAD_BYTES`` is the 413 ``POST /sessions`` gives; the file is decoded as ingest decodes
    it (``pipeline.read_laps``), and a file ingest refuses gets ``POST /sessions``'s status and
    detail through ``http_status_detail`` (400, 413); a file whose derived session id
    (``mapping.derive_session_id`` of its device and start) is not ``session_id`` is a 409 naming
    both ids and both start instants. Otherwise ``db.attach_session_laps`` replaces the session's
    ``laps`` and ``workout_steps`` rows and sets ``laps_read_at``, writing no other table or
    column, and the 200 carries the counts. Repeating the call gives the same rows.
    """
    conn = db.get_connection()
    try:
        stored_start = db.session_start_time(conn, session_id)
    finally:
        conn.close()
    if stored_start is None:
        raise HTTPException(404, f"session {session_id} not found")

    raw = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"upload exceeds {MAX_UPLOAD_BYTES} byte limit")
    try:
        read = ingest_pipeline.read_laps(raw)
    except (NotAFitFileError, FitParseFailure, TooManyRecordsError, MissingCanonicalFieldError) as exc:
        status, detail = http_status_detail(exc)
        raise HTTPException(status, detail) from exc
    if read.session_id != session_id:
        raise HTTPException(
            409,
            f"the file is session {read.session_id} (start {read.start_time}), not session {session_id} "
            f"(start {stored_start}); nothing was written",
        )

    conn = db.get_connection()
    try:
        attached = db.attach_session_laps(conn, session_id, read.laps, read.steps)
    finally:
        conn.close()
    if not attached:
        raise HTTPException(404, f"session {session_id} not found")
    return SessionLapsAttached(session_id=session_id, laps=len(read.laps), workout_steps=len(read.steps))


# ---------------------------------------------------------------------------
# POST /laps/candidates (F025)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place. The decision lives
# in lap_candidates, with race_tags' start-second lookup; the rows are read
# by db.read_lap_candidate_rows in a transaction it rolls back.
# ---------------------------------------------------------------------------
from runcoach_api import lap_candidates
from runcoach_api.schemas import LapCandidatesRequest, LapCandidatesResult


@app.post(
    "/laps/candidates",
    response_model=LapCandidatesResult,
    operation_id="matchLapCandidates",
    tags=["Sessions"],
)
def match_lap_candidates(request: LapCandidatesRequest) -> LapCandidatesResult:
    """Match listed Connect runs to stored runs by start second (F025 reference section 5 step 2).

    ``LapCandidatesRequest`` screens the whole body first (a 422 reads nothing). Each item is
    answered ``matched`` (exactly one stored running session at its start second, resting captures
    excluded, with that session's ``laps_read_at``), ``not_stored`` or ``ambiguous``, in request
    order. Distance and duration are never compared: the attach endpoint's identity check on the
    file proves the match. Read-only: nothing is written.
    """
    items = [item.model_dump() for item in request.items]
    conn = db.get_connection()
    try:
        rows = db.read_lap_candidate_rows(conn, [item["start_time"] for item in items])
    finally:
        conn.close()
    return LapCandidatesResult(items=lap_candidates.decide(items, rows))


# ---------------------------------------------------------------------------
# b and the load chart for one request (F029, F032)
#
# Appended below the earlier routes, as the routes above are, so the lines
# cited by number stay in place. Everything it reads (db, load_chart,
# riegel_b, functools, HTTPException, dataclasses) is imported by the blocks
# above; sqlite3 is its own. GET /state calls _riegel_at; the goal routes read
# the same estimate, chart and rows from it.
# ---------------------------------------------------------------------------
import sqlite3


@dataclasses.dataclass(frozen=True)
class RiegelAt:
    """What one request knows about b: the estimate at the instant, the load chart it was screened
    against, the threshold rows and unreadable list from the same snapshot (``threshold_pace``
    reads them), the raw Riegel rows, the critical-speed rows (empty unless the caller passed
    ``cs_needs_records``) and the response rows (empty unless the caller passed
    ``response_window``)."""

    estimate: riegel_b.RiegelEstimate
    chart: load_chart.LoadChart
    threshold_rows: list[dict]
    threshold_unreadable: list[dict]
    riegel_rows: list[dict]
    cs_rows: list[dict] = dataclasses.field(default_factory=list)
    response_rows: list[dict] = dataclasses.field(default_factory=list)


def _riegel_at(
    conn: sqlite3.Connection,
    instant: datetime.datetime,
    zone: ZoneInfo,
    today: datetime.date,
    *,
    cs_needs_records: Callable[[dict], bool] | None = None,
    response_window: tuple[str, str] | None = None,
) -> RiegelAt:
    """b and the load chart at ``instant`` from one ``db.read_state_inputs`` snapshot on ``conn``.

    The snapshot's factory builds the chart from the saved load rows (``load_chart.build_chart``
    to ``today``, the athlete's local date in ``zone``); a chart that cannot be built (a session
    with no saved load row, a naive or unparseable stored ``start_time``) is the route's 500 with
    the chart's own message, raised here so every caller answers it alike. The Riegel predicate,
    bound to the instant, the chart's fitness lookup (``_riegel_fitness``) and the zone, decides
    which races' F013 features the snapshot reads; ``riegel_b.estimate`` then screens and fits the
    Riegel rows against that same lookup. The workout names come from the config cached at
    startup. Nothing is written; the caller owns ``conn``.

    ``cs_needs_records`` (F033, ``GET /state`` only) is handed to the snapshot only when given, so
    it also reads the critical-speed rows; the goal routes never pass it and read none. So is
    ``response_window`` (F039, ``GET /state`` only): given, the snapshot also reads the response
    rows of the running sessions starting in that window (``db.read_state_inputs``).
    """
    config = db._load_config_cached()
    charts: list[load_chart.LoadChart] = []

    def make_needs_features(load_rows: list) -> Callable[[dict], bool]:
        try:
            chart = load_chart.build_chart(load_rows, zone, today)
        except ValueError as exc:
            raise HTTPException(500, str(exc)) from exc
        charts.append(chart)
        return functools.partial(riegel_b.needs_features, instant=instant, fitness=_riegel_fitness(chart), zone=zone)

    cs = {} if cs_needs_records is None else {"cs_needs_records": cs_needs_records}
    if response_window is not None:
        cs["response_window"] = response_window
    inputs = db.read_state_inputs(conn, config.threshold_workout_names, make_needs_features, **cs)
    (chart,) = charts
    estimate = riegel_b.estimate(inputs.riegel_rows, instant, _riegel_fitness(chart), zone)
    return RiegelAt(
        estimate=estimate,
        chart=chart,
        threshold_rows=inputs.threshold_rows,
        threshold_unreadable=inputs.threshold_unreadable,
        riegel_rows=inputs.riegel_rows,
        cs_rows=inputs.cs_rows,
        response_rows=inputs.response_rows,
    )


# ---------------------------------------------------------------------------
# POST /goal/preview (F032)
#
# Appended below the earlier routes, as the routes above are, so the lines
# cited by number stay in place. The projection is metrics.pace_target's,
# pure; this block reads the clock once, parses as_of as GET /state does,
# dates the race, builds b and the chart through _riegel_at, joins the race
# names and composes the response. Nothing is written.
# ---------------------------------------------------------------------------
from collections.abc import Mapping

from runcoach_api.metrics import pace_target
from runcoach_api.schemas import (
    GoalConfidence,
    GoalContract,
    GoalContractInput,
    GoalCourseInput,
    GoalLeaveOneOut,
    GoalLeaveOneOutSet,
    GoalNewestRace,
    GoalPreviewInput,
    GoalProvenance,
    GoalRace,
    GoalRaceUsed,
    GoalTimeGap,
    PaceTarget,
    PaceTargetCourse,
    PaceTargetInterval,
    PaceTargetParameters,
    PaceTargetValue,
)


def _body_validation_error(loc: tuple[str, ...], message: str, value: object) -> RequestValidationError:
    """A 422 in FastAPI's own shape for a body value the schema cannot screen alone."""
    return RequestValidationError([{"type": "value_error", "loc": ("body", *loc), "msg": f"Value error, {message}", "input": value}])


def _as_of_local_date(instant: datetime.datetime, zone: ZoneInfo, as_of: str | None) -> datetime.date:
    """The local date of ``instant`` in ``zone``, or a 422 on ``("query", "as_of")`` when that date
    would fall outside the calendar (a UTC instant on 0001-01-01 read west of UTC), which
    ``parse_as_of`` checks in UTC only."""
    try:
        return instant.astimezone(zone).date()
    except OverflowError as exc:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("query", "as_of"),
                    "msg": f"Value error, {as_of!r} falls before the calendar's first day in {zone.key}",
                    "input": as_of,
                }
            ]
        ) from exc


def _fitness_now(chart: load_chart.LoadChart, reference_date: datetime.date) -> float | None:
    """The chart's CTL on the local day before ``reference_date``, the same day-before reading as
    the races' ``fitness_before``; ``None`` when the chart has no such day, as on 0001-01-01, whose
    day before is outside the calendar."""
    if reference_date == datetime.date.min:
        return None
    wanted = reference_date - datetime.timedelta(days=1)
    for day in chart.days:
        if day.date == wanted:
            return day.ctl
    return None


def _leave_one_out_row(row: pace_target.LeaveOneOut) -> GoalLeaveOneOut:
    return GoalLeaveOneOut(
        session_id=row.session_id,
        route=row.route,
        projected_time_s=row.time_s,
        shift=row.shift,
        sets_the_line=row.sets_the_line,
    )


def _confidence_value(
    value: float | None, low: float | None, high: float | None, unit: str, label: str | None, provisional: bool
) -> PaceTargetValue | None:
    if value is None or label is None:
        return None
    interval = None if low is None or high is None else PaceTargetInterval(low=low, high=high)
    return PaceTargetValue(value=value, unit=unit, interval=interval, confidence=label, provisional=provisional)


def _pace_target(
    at: RiegelAt,
    instant: datetime.datetime,
    zone: ZoneInfo,
    race: GoalRace,
    target_time_s: float | None,
    names: Mapping[str, str | None],
    fitness_now: float | None,
    course: Mapping | None = None,
) -> PaceTarget:
    """The response for one request: ``pace_target.project`` over the races behind F029's efforts
    (re-fitted there, so the bar is decided on them), then the label, the fitness context and the
    goal-time gap beside it. The goal time goes into ``project`` so a gap that is not finite is
    ``projection_not_finite``; ``goal_time_gap`` itself screens nothing.

    With a stored ``course`` (F042 reference section 3) the line is read at ``D_eq = r * D`` and the
    pace stays over ``D``; a second projection at ``D`` with no course gives what the hills add, and
    the assumptions lead with ``hills_by_grade_only``. The caller has checked the course's length."""
    estimate = at.estimate
    races = [pace_target.Race.from_effort(effort) for effort in estimate.efforts]
    line_distance_m = None if course is None else course["hill_ratio"] * race.distance_m
    projection = pace_target.project(
        races, estimate, race.distance_m, target_time_s=target_time_s, line_distance_m=line_distance_m
    )
    served_course = None if course is None else _course_on_target(course, race.distance_m, projection, races, estimate)
    fitness = pace_target.fitness_context(races, fitness_now)
    confidence = pace_target.label(projection, races, below_one=estimate.below_one, fitness=fitness)
    gap = pace_target.goal_time_gap(projection, target_time_s)
    label = None if confidence is None else confidence.label
    # The weights alone: a re-fit would divide by a D_eq that F029 has already refused as not finite.
    n_eff = riegel_b.effective_count([r.weight for r in races]) if races else None
    newest = fitness.newest_race
    leave_one_out = None
    if projection.leave_one_out is not None:
        leave_one_out = GoalLeaveOneOutSet(
            races=[_leave_one_out_row(row) for row in projection.leave_one_out],
            largest=None if projection.largest is None else _leave_one_out_row(projection.largest),
        )
    return PaceTarget(
        as_of=instant,
        timezone=zone.key,
        race=race,
        target_time_s=target_time_s,
        unavailable=projection.unavailable,
        route=projection.route,
        projected_time_s=_confidence_value(
            projection.time_s, projection.interval_low, projection.interval_high, "s", label, projection.provisional
        ),
        avg_pace_s_per_km=_confidence_value(
            projection.pace_s_per_km, projection.pace_low, projection.pace_high, "s/km", label, projection.provisional
        ),
        halfwidth=projection.halfwidth,
        confidence=None
        if confidence is None
        else GoalConfidence(
            label=confidence.label,
            basis=confidence.basis,
            uncertainty=confidence.uncertainty,
            reasons=list(confidence.reasons),
        ),
        goal_time_gap=None
        if gap is None
        else GoalTimeGap(gap_s=gap.gap_s, gap_fraction=gap.gap_fraction, within_range=gap.within_range),
        provenance=GoalProvenance(
            b=estimate.value,
            error=estimate.error,
            label=estimate.confidence,
            population_default=estimate.population_default,
            n_eff=n_eff,
            races=[
                GoalRaceUsed(
                    session_id=effort.session_id,
                    name=names.get(effort.session_id),
                    start_time=effort.start_time,
                    gap_equivalent_m=effort.gap_equivalent_m,
                    duration_s=effort.duration_s,
                    weight=effort.weight,
                    residual=effort.residual,
                    fitness_before=effort.fitness_before,
                )
                for effort in estimate.efforts
            ],
            newest_race=None
            if newest is None
            else GoalNewestRace(
                session_id=newest.session_id, name=names.get(newest.session_id), start_time=newest.start_time
            ),
            fitness_at_races=fitness.fitness_at_races,
            fitness_now=fitness.fitness_now,
        ),
        leave_one_out=leave_one_out,
        effort_note=None,
        assumptions=list(pace_target.assumptions(course=course is not None)),
        parameters=PaceTargetParameters(**dict(projection.parameters)),
        gap_to_goal=None,
        course=served_course,
    )


def _course_on_target(
    course: Mapping,
    distance_m: float,
    projection: pace_target.Projection,
    races: list[pace_target.Race],
    estimate: riegel_b.RiegelEstimate,
) -> PaceTargetCourse:
    """``PaceTarget.course`` (F042 reference section 5): the stored figures, the stretch ``D / L -
    1``, ``d_eq_m = r * D``, and the course time against the projection at ``D`` with no course
    (null when either is unavailable)."""
    flat = pace_target.project(races, estimate, distance_m)
    hills_add_s = hills_add_fraction = None
    if projection.time_s is not None and flat.time_s is not None:
        hills_add_s = projection.time_s - flat.time_s
        hills_add_fraction = hills_add_s / flat.time_s
    return PaceTargetCourse(
        course_id=course["id"],
        name=course["name"],
        source=course["source"],
        length_m=course["length_m"],
        stretch=distance_m / course["length_m"] - 1,
        climb_m=course["climb_m"],
        descent_m=course["descent_m"],
        net_elevation_m=course["net_elevation_m"],
        hill_ratio=course["hill_ratio"],
        d_eq_m=course["hill_ratio"] * distance_m,
        interpolated_fraction=course["interpolated_fraction"],
        clamped_fraction=course["clamped_fraction"],
        hills_add_s=hills_add_s,
        hills_add_fraction=hills_add_fraction,
    )


def _goal_course(conn: sqlite3.Connection, course_id: str, distance_m: float) -> dict:
    """The stored course ``course_id`` checked against the race distance: 404 ``course_not_found``
    for an unknown id, 422 ``course_length_mismatch`` naming both lengths when it is more than 5 %
    off (F042 reference section 3): ``abs(L / D - 1) > course.MAX_LENGTH_MISMATCH * (1 + 1e-9)``,
    the constant of F042 reference section 1's ``max_length_mismatch`` in ``metrics/course.py``
    (imported below as ``course_profile``)."""
    course = db.read_course(conn, course_id)
    if course is None:
        raise HTTPException(404, "course_not_found")
    length_m = course["length_m"]
    if abs(length_m / distance_m - 1) > course_profile.MAX_LENGTH_MISMATCH * (1 + 1e-9):
        raise HTTPException(
            422,
            {
                "code": "course_length_mismatch",
                "message": f"the course is {length_m:.1f} m against the race's {distance_m:.1f} m, more than 5 % off",
                "length_m": length_m,
                "distance_m": distance_m,
            },
        )
    return course


@app.post(
    "/goal/preview",
    response_model=PaceTarget,
    operation_id="previewGoal",
    tags=["Goal"],
    responses={404: {"description": 'An unknown `course_id`: `{"detail": "course_not_found"}`.'}},
)
def preview_goal(body: GoalPreviewInput, as_of: str | None = Query(None)) -> PaceTarget:
    """The projection for a proposed goal, nothing stored (F032 reference sections 2, 5 and 6).

    The clock is read once; ``as_of`` is parsed as ``GET /state`` parses it (a ``ValueError`` is a
    422 on the query parameter, as is an instant whose local date falls before 0001-01-01). The
    reference date is the local date of the instant used, in
    ``athlete_timezone``: the race's ``date`` defaults to it, and a date before it is a 422 on
    ``race.date``, so a preview can backtest a past race through ``as_of``. ``_riegel_at`` builds
    b and the load chart on one read snapshot (its 500 when the chart cannot be built stands);
    ``fitness_now`` is the chart's CTL on the local day before the reference date; the race names
    are joined from the session rows by id (null when the row has none). The projection, label,
    gap and assumptions are ``metrics.pace_target``'s.
    """
    config = db._load_config_cached()
    zone = ZoneInfo(config.athlete_timezone)
    now = _utcnow()
    instant = _query_as_of(as_of, zone, now)
    today = now.astimezone(zone).date()
    reference_date = _as_of_local_date(instant, zone, as_of)
    race_date = reference_date if body.race.date is None else datetime.date.fromisoformat(body.race.date)
    if race_date < reference_date:
        raise _body_validation_error(
            ("race", "date"),
            f"the race date {race_date.isoformat()} is before the reference date {reference_date.isoformat()}",
            body.race.date,
        )

    race = GoalRace(date=race_date.isoformat(), distance_m=body.race.distance_m, name=body.race.name)
    conn = db.get_connection()
    try:
        course = None if body.course_id is None else _goal_course(conn, body.course_id, race.distance_m)
        return _projection(
            conn, instant, zone, today, race, body.target_time_s, reference_date=reference_date, course=course
        )
    finally:
        conn.close()


def _projection(
    conn: sqlite3.Connection,
    instant: datetime.datetime,
    zone: ZoneInfo,
    today: datetime.date,
    race: GoalRace,
    target_time_s: float | None,
    *,
    reference_date: datetime.date,
    course: Mapping | None = None,
) -> PaceTarget:
    """The projection every goal route serves: b and the chart at ``instant`` through
    ``_riegel_at`` (its 500 when the chart cannot be built stands), the race names joined by id,
    ``fitness_now`` the chart's CTL on the local day before ``reference_date``, composed by
    ``_pace_target``. ``reference_date`` is the caller's: the local date ``_as_of_local_date``
    gave the instant (preview and ``GET /goal``) or today (``PUT /goal``), so the instant's local
    date is never recomputed here. Nothing is written; the caller owns ``conn``, which is left
    outside any transaction (the state reader rolls its own back). ``course`` is a stored course
    the caller has checked against the race distance, or None."""
    at = _riegel_at(conn, instant, zone, today)
    names = db.read_session_names(conn, [effort.session_id for effort in at.estimate.efforts])
    return _pace_target(
        at, instant, zone, race, target_time_s, names, _fitness_now(at.chart, reference_date), course
    )


# ---------------------------------------------------------------------------
# PUT /goal and GET /goal (F032)
#
# Appended below the preview, which they share _projection with. PUT judges
# the race date against the athlete's local today by the wall clock, computes
# the projection on F029's read snapshot first and only then writes the row in
# db.write_goal's own short BEGIN IMMEDIATE, so a projection that raises
# stores nothing. GET serves the active row whatever as_of is; as_of moves the
# projection only, and status is derived from the instant used, never stored.
# ---------------------------------------------------------------------------


def _goal_contract(
    row: dict,
    race: GoalRace,
    target: PaceTarget,
    reference_date: datetime.date,
    course_carried: bool | None = None,
    course: dict | None = None,
) -> GoalContract:
    """The served goal: the row's id as a string, ``completed`` when the race date is before
    ``reference_date`` (the local date of the instant the projection is for), else ``active``;
    ``course_carried`` as ``PUT /goal`` decided it, null on every other route; ``course_missing``
    the row's ``course_id`` when ``course`` (the courses row the projection read) is None, else
    null."""
    completed = datetime.date.fromisoformat(row["race_date"]) < reference_date
    return GoalContract(
        id=str(row["id"]),
        race=race,
        target_time_s=row["target_time_s"],
        status="completed" if completed else "active",
        created_at=row["created_at"],
        target=target,
        course_carried=course_carried,
        course_missing=row["course_id"] if row["course_id"] is not None and course is None else None,
    )


_GOAL_CHANGED = {409: {"description": 'The active goal changed meanwhile: `{"detail": "goal_changed"}`; nothing is stored.'}}


@app.put("/goal", response_model=GoalContract, operation_id="setGoal", tags=["Goal"], responses=_GOAL_CHANGED)
def set_goal(body: GoalContractInput) -> GoalContract:
    """Store the goal race as the active one and serve it with its projection (F032 AC1 and AC2,
    reference sections 2 and 6).

    The reference date is the athlete's local today by the wall clock (``_utcnow`` in
    ``athlete_timezone``); ``PUT`` takes no ``as_of``. A race date before it is a 422 on
    ``race.date`` and nothing is stored. The projection is computed first, as of now, on F029's
    read snapshot; ``db.write_goal`` then supersedes the active row and inserts the new one in one
    short ``BEGIN IMMEDIATE`` with ``created_at`` the same instant. A projection that raises (the
    chart's 500 for a running session with no saved load row) never reaches the write. The stored
    row never carries the projection or the status: both are recomputed on every read.

    The course (F042 reference section 5): the snapshot reads the active goal and its course; the
    course carries over when ``race.date`` and ``race.distance_m`` both equal the active goal's
    (``course_carried`` true, the projection on the course), else it is dropped (false); null when
    the old goal had none. A carried ``course_id`` with no ``courses`` row is kept on the new row
    (a restored store gets its hills back), projected flat and named by ``course_missing``. The
    write re-reads the active row; when it is no longer the row the
    snapshot read, or its course is no longer the course the snapshot read (a ``PUT`` or ``DELETE
    /goal/course`` meanwhile), 409 ``goal_changed`` and nothing is stored.
    """
    config = db._load_config_cached()
    zone = ZoneInfo(config.athlete_timezone)
    now = _utcnow()
    today = now.astimezone(zone).date()
    race_date = datetime.date.fromisoformat(body.race.date)
    if race_date < today:
        raise _body_validation_error(
            ("race", "date"),
            f"the race date {race_date.isoformat()} is before today {today.isoformat()} in {zone.key}",
            body.race.date,
        )
    race = GoalRace(date=race_date.isoformat(), distance_m=body.race.distance_m, name=body.race.name)
    conn = db.get_connection()
    try:
        active = db.read_active_goal(conn)
        old_course_id = None if active is None else active["course_id"]
        course_carried = None
        course = None
        if old_course_id is not None:
            course_carried = active["race_date"] == race.date and active["distance_m"] == race.distance_m
            course = db.read_course(conn, old_course_id) if course_carried else None
        target = _projection(conn, now, zone, today, race, body.target_time_s, reference_date=today, course=course)
        try:
            row = db.write_goal(
                conn,
                name=body.race.name,
                race_date=race.date,
                distance_m=body.race.distance_m,
                target_time_s=body.target_time_s,
                now=now.isoformat(),
                expected_active_id=None if active is None else active["id"],
                course_id=old_course_id if course_carried else None,
                expected_course_id=old_course_id,
            )
        except db.GoalChanged:
            raise HTTPException(409, "goal_changed") from None
    finally:
        conn.close()
    return _goal_contract(row, race, target, today, course_carried, course)


@app.get(
    "/goal",
    response_model=GoalContract,
    operation_id="getGoal",
    tags=["Goal"],
    responses={404: {"description": 'No active goal: `{"detail": "no_goal"}`.'}},
)
def get_goal(as_of: str | None = Query(None)) -> GoalContract:
    """The active goal with its projection at the instant used (F032 AC1, reference sections 2
    and 6).

    The active row is served whatever ``as_of`` is; ``as_of`` (parsed as ``GET /state`` parses it,
    a ``ValueError`` or a local date before 0001-01-01 a 422 on the query parameter) moves the
    projection only. ``status`` is
    ``completed`` when the race date is before the local date of that instant in
    ``athlete_timezone``, derived here and never written; a completed goal still serves its
    projection. No active row: 404 ``{"detail": "no_goal"}``. With a course attached (F042), the
    projection is read on it and ``target.course`` serves it; a ``course_id`` with no ``courses`` row
    is projected flat and named by ``course_missing``. Nothing is written.
    """
    config = db._load_config_cached()
    zone = ZoneInfo(config.athlete_timezone)
    now = _utcnow()
    instant = _query_as_of(as_of, zone, now)
    today = now.astimezone(zone).date()
    reference_date = _as_of_local_date(instant, zone, as_of)
    conn = db.get_connection()
    try:
        row = db.read_active_goal(conn)
        if row is None:
            raise HTTPException(404, "no_goal")
        race = GoalRace(date=row["race_date"], distance_m=row["distance_m"], name=row["name"])
        course = None if row["course_id"] is None else db.read_course(conn, row["course_id"])
        target = _projection(
            conn, instant, zone, today, race, row["target_time_s"], reference_date=reference_date, course=course
        )
    finally:
        conn.close()
    return _goal_contract(row, race, target, reference_date, course=course)


# ---------------------------------------------------------------------------
# POST /courses, POST /courses/from-run, GET /courses and GET /courses/{course_id} (F042)
#
# Appended below the goal routes with its own imports, so the lines cited by number above stay in
# place. A course is a snapshot stored at add (F042 reference sections 2.1, 2.2 and 5): a GPX file
# is read by ingestion.gpx and profiled by metrics.course; a recorded run's figures are its
# features' (session_features, as GET /sessions/{id}/features computes them) and its stored profile
# is its own distance and stored altitude resampled to the 5 m grid. db.insert_course answers a
# duplicate (the same bytes, the same run) with the stored course, served as a 200. The reads write
# nothing. A refusal is a 422 whose detail is {"code", "message"} plus the figure it names.
# ---------------------------------------------------------------------------
import hashlib

from runcoach_api.ingestion import gpx
from runcoach_api.metrics import course as course_profile
from runcoach_api.metrics import segments
from runcoach_api.metrics.finite import finite
from runcoach_api.schemas import Course, CourseFromRunInput

_COURSE_REFUSALS = {
    404: {"description": 'Unknown session: `{"detail": "session_not_found"}`.'},
    422: {"description": 'A refused course: `{"detail": {"code", "message", ...}}`, or a request validation error.'},
}


def _course_refused(code: str, message: str, **named: object) -> HTTPException:
    """The 422 of a refused course: its code, a sentence, and the figure it names."""
    return HTTPException(422, {"code": code, "message": message, **named})


def _served_course(row: dict) -> Course:
    return Course(**{field: row[field] for field in Course.model_fields})


def _stored_grid(grid: course_profile.CourseGrid) -> dict:
    """The profile column: the 5 m grid's distances, elevations and positions (null without)."""
    return {
        "grid_m": course_profile.COURSE_GRID_M,
        "distance_m": grid.distance_m,
        "elevation_m": grid.elevation_m,
        "lat": grid.lat,
        "lon": grid.lon,
    }


def _store_course(row: dict, response: Response) -> Course:
    """Insert ``row`` stamped now; a stored duplicate is served as it is, with a 200."""
    conn = db.get_connection()
    try:
        stored, created = db.insert_course(conn, {**row, "created_at": _utcnow().isoformat()})
    finally:
        conn.close()
    if not created:
        response.status_code = 200
    return _served_course(stored)


def _run_grid(points: list[dict]) -> course_profile.CourseGrid | None:
    """A run's profile on the 5 m grid (reference section 2.1): its reconstructed distance (the
    time base's ``s``, which a stationary pause does not advance) against its stored altitude, with
    lat and lon when every point carries both. Records without a finite ``t`` are dropped as
    ``segments.screen`` drops them and points without a finite altitude are skipped. None when
    fewer than two points remain or they span no distance."""
    kept = [point for point in points if finite(point["t"]) is not None]
    tb = segments.build_time_base(segments.screen(kept))
    usable = [(s, point) for s, point in zip(tb.s, kept) if finite(point["altitude"]) is not None]
    if len(usable) < 2 or not usable[-1][0] > 0.0:
        return None
    s = [distance for distance, _point in usable]
    elevation = [float(point["altitude"]) for _s, point in usable]
    lat = [finite(point["lat"]) for _s, point in usable]
    lon = [finite(point["lon"]) for _s, point in usable]
    if any(value is None for value in lat + lon):
        return course_profile.resample(s, elevation)
    return course_profile.resample(s, elevation, lat, lon)  # type: ignore[arg-type]


@app.post(
    "/courses",
    response_model=Course,
    status_code=201,
    operation_id="addCourse",
    tags=["Goal"],
    responses={
        200: {"model": Course, "description": "The same bytes were added before: the stored course, first name kept."},
        413: {"description": "The file is larger than the upload ceiling."},
        422: _COURSE_REFUSALS[422],
    },
)
def add_course(
    response: Response,
    file: UploadFile = File(...),  # noqa: B008 -- FastAPI's parameter idiom
    name: str | None = Form(None, max_length=200),
) -> Course:
    """Add a course from a GPX file (F042 AC2 and AC3, reference section 2.2).

    The file is read with the FIT upload's ``read(MAX_UPLOAD_BYTES + 1)`` guard (an upload without a
    declared length; a declared one over the ceiling is already the middleware's 413), parsed by
    ``gpx.read_gpx`` and profiled by ``course.profile``. A refusal of either is a 422 with its code
    (``course_not_gpx``, ``course_point_invalid`` with the point's ``index``,
    ``course_too_few_points``, ``course_too_long``) and nothing is stored. The name is ``name``, else
    the file's own (``read_gpx``'s default). Stored with the sha256 of the bytes: 201 for a new
    course, 200 with the stored one (its first name) for the same bytes again.
    """
    raw = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"upload exceeds {MAX_UPLOAD_BYTES} byte limit")
    try:
        parsed = gpx.read_gpx(raw, file.filename or "course.gpx")
    except gpx.GpxRefused as exc:
        named = {} if exc.index is None else {"index": exc.index}
        raise _course_refused(exc.code, exc.detail, **named) from None
    figures = course_profile.profile(parsed.points)
    if isinstance(figures, course_profile.CourseRefused):
        raise _course_refused(figures.code, figures.detail)
    row = {
        "name": name or parsed.name,
        "source": "gpx",
        "source_session_id": None,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "length_m": figures.length_m,
        "climb_m": figures.climb_m,
        "descent_m": figures.descent_m,
        "net_elevation_m": figures.net_elevation_m,
        "hill_ratio": figures.hill_ratio,
        "interpolated_fraction": figures.interpolated_fraction,
        "clamped_fraction": figures.clamped_fraction,
        "profile": _stored_grid(figures.grid),
    }
    return _store_course(row, response)


def _run_course_default_name(session_id: str, run_name: str | None, start_time: str) -> str:
    """A run course's name when none is given: the run's local date in ``athlete_timezone``, bucketed
    as ``GET /sessions?on=`` buckets it, then the run's name stripped, or the date alone for a run with
    none or a whitespace-only one; cut to the 200 characters a given name may hold."""
    zone = ZoneInfo(db._load_config_cached().athlete_timezone)
    day, _instant = hrv_trend.local_day(session_id, start_time, zone)
    name = (run_name or "").strip()
    return (f"{day.isoformat()} {name}" if name else day.isoformat())[:200]


@app.post(
    "/courses/from-run",
    response_model=Course,
    status_code=201,
    operation_id="addCourseFromRun",
    tags=["Goal"],
    responses={
        200: {"model": Course, "description": "The run was added before: the stored course, first name kept."},
        **_COURSE_REFUSALS,
    },
)
def add_course_from_run(body: CourseFromRunInput, response: Response) -> Course:
    """Add a course from a stored run (F042 AC1, reference section 2.1).

    An unknown session is 404 ``session_not_found``; a sport other than running is 422
    ``course_session_not_running``; a ``gap_coverage`` below 1 or unavailable is 422
    ``course_run_not_graded`` with the share as ``gap_coverage`` (null when unavailable); a run
    whose distance is over ``course.MAX_COURSE_LENGTH_M`` is 422 ``course_too_long`` (the GPX
    path's refusal, checked before the profile's grid is built). The
    figures are the run's features: ``length_m`` its distance, ``hill_ratio`` = ``avg_pace /
    gap_avg_pace``, climb and descent its total ascent and descent, ``clamped_fraction`` its
    ``grade_clamped_fraction``, ``interpolated_fraction`` 0. The course holds the run's id in
    ``source_session_id``: deleting the run leaves it. The name is ``name`` as given, else (absent,
    null or empty: an empty name takes the default) the run's local date in ``athlete_timezone`` and
    its name (``"2026-06-06 Late half"``), the date alone when the run has no name. 201 for a new
    course, 200 with the stored one (its first name) for the same run again.
    """
    conn = db.get_connection()
    try:
        inputs = db.read_session_feature_inputs(conn, body.session_id)
        if inputs is None:
            raise HTTPException(404, "session_not_found")
        session, rows = inputs
        if session["sport"] != "running":
            raise _course_refused(
                "course_session_not_running",
                f"session {body.session_id} is {session['sport']}, not a run",
                sport=session["sport"],
            )
        features = session_features.compute_session_features(session, rows)
        share = features["gap_coverage"]
        if share is None or share < 1.0:
            said = "unavailable" if share is None else f"{share:.6f}"
            raise _course_refused(
                "course_run_not_graded",
                f"the run is graded over {said} of its distance; a course needs all of it (1.0)",
                gap_coverage=share,
            )
        too_long = course_profile.length_refusal(features["features"]["distance_m"]["value"])
        if too_long is not None:
            raise _course_refused(too_long.code, too_long.detail)
        points = db.read_course_run_points(conn, body.session_id)
        name_and_start = db.read_session_name_and_start(conn, body.session_id)
        if name_and_start is None:  # deleted since its features were read
            raise HTTPException(404, "session_not_found")
        run_name, start_time = name_and_start
    finally:
        conn.close()
    values = {key: feature["value"] for key, feature in features["features"].items()}
    grid = _run_grid(points)
    net = 0.0 if grid is None else grid.elevation_m[-1] - grid.elevation_m[0]
    row = {
        "name": body.name or _run_course_default_name(body.session_id, run_name, start_time),
        "source": "run",
        "source_session_id": body.session_id,
        "sha256": None,
        "length_m": values["distance_m"],
        "climb_m": values["total_ascent_m"],
        "descent_m": values["total_descent_m"],
        "net_elevation_m": net,
        "hill_ratio": values["avg_pace_s_per_km"] / values["gap_avg_pace_s_per_km"],
        "interpolated_fraction": 0.0,
        "clamped_fraction": features["grade_clamped_fraction"],
        "profile": None if grid is None else _stored_grid(grid),
    }
    return _store_course(row, response)


@app.get("/courses", response_model=list[Course], operation_id="listCourses", tags=["Goal"])
def list_courses() -> list[Course]:
    """Every course, newest first, with its stored figures (F042 reference section 5). Writes nothing."""
    conn = db.get_connection()
    try:
        rows = db.list_courses(conn)
    finally:
        conn.close()
    return [_served_course(row) for row in rows]


@app.get(
    "/courses/{course_id}",
    response_model=Course,
    operation_id="getCourse",
    tags=["Goal"],
    responses={404: {"description": '`{"detail": "course_not_found"}`.'}},
)
def get_course(course_id: str) -> Course:
    """One course by id with its stored figures; 404 ``course_not_found``. Writes nothing."""
    conn = db.get_connection()
    try:
        row = db.read_course(conn, course_id)
    finally:
        conn.close()
    if row is None:
        raise HTTPException(404, "course_not_found")
    return _served_course(row)


# ---------------------------------------------------------------------------
# PUT and DELETE /goal/course (F042)
#
# Both update the active goal row's course_id in place through db.set_goal_course, whose
# BEGIN IMMEDIATE re-reads the active row: a row superseded since this route's snapshot is a 409
# goal_changed and nothing is stored. The projection is computed before the write, as PUT /goal's
# is, so a projection that raises stores nothing. The goal is served as GET /goal serves it now.
# ---------------------------------------------------------------------------


def _set_course(course_id: str | None) -> GoalContract:
    config = db._load_config_cached()
    zone = ZoneInfo(config.athlete_timezone)
    now = _utcnow()
    today = now.astimezone(zone).date()
    conn = db.get_connection()
    try:
        row = db.read_active_goal(conn)
        if row is None:
            raise HTTPException(404, "no_goal")
        race = GoalRace(date=row["race_date"], distance_m=row["distance_m"], name=row["name"])
        course = None if course_id is None else _goal_course(conn, course_id, race.distance_m)
        target = _projection(conn, now, zone, today, race, row["target_time_s"], reference_date=today, course=course)
        try:
            stored = db.set_goal_course(conn, row["id"], course_id)
        except db.GoalChanged:
            raise HTTPException(409, "goal_changed") from None
    finally:
        conn.close()
    return _goal_contract(stored, race, target, today, course=course)


@app.put(
    "/goal/course",
    response_model=GoalContract,
    operation_id="attachGoalCourse",
    tags=["Goal"],
    responses={
        404: {"description": 'No active goal: `{"detail": "no_goal"}`; an unknown course: `{"detail": "course_not_found"}`.'},
        **_GOAL_CHANGED,
        422: {
            "description": 'A course more than 5 % off the race distance: `{"detail": {"code": '
            '"course_length_mismatch", "message", "length_m", "distance_m"}}`, or a request validation error.'
        },
    },
)
def attach_goal_course(body: GoalCourseInput) -> GoalContract:
    """Attach a stored course to the active goal, a completed one included, and serve the goal with
    its projection read on the course (F042 AC6, reference sections 3 and 5).

    No active goal is 404 ``no_goal``; an unknown course 404 ``course_not_found``; a course whose
    length is more than 5 % off the goal distance 422 ``course_length_mismatch`` naming both. The
    active row's ``course_id`` is updated in place; a row superseded since the snapshot is 409
    ``goal_changed`` and nothing is stored.
    """
    return _set_course(body.course_id)


@app.delete(
    "/goal/course",
    response_model=GoalContract,
    operation_id="detachGoalCourse",
    tags=["Goal"],
    responses={404: {"description": 'No active goal: `{"detail": "no_goal"}`.'}, **_GOAL_CHANGED},
)
def detach_goal_course() -> GoalContract:
    """Detach the active goal's course and serve the goal with its flat projection (F042 AC6). No
    active goal is 404 ``no_goal``; a row superseded since the snapshot is 409 ``goal_changed``."""
    return _set_course(None)


# ---------------------------------------------------------------------------
# Critical speed and D' for GET /state (F033)
#
# Appended below the earlier routes, as the routes above are, so the lines
# cited by number stay in place. The screen and the fit are
# metrics.critical_speed's, pure; GET /state binds its predicate to the
# instant, reads the rows through _riegel_at's snapshot and serves the
# result through _cs_determinant. The goal routes do not read it.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import critical_speed
from runcoach_api.schemas import CriticalSpeedDeterminant


def _cs_needs_records(instant: datetime.datetime, zone: ZoneInfo) -> Callable[[dict], bool]:
    """``critical_speed.needs_records`` bound to the instant and the zone: the snapshot's
    critical-speed predicate. It reads stored values only and never raises on a row."""
    return functools.partial(critical_speed.needs_records, instant=instant, zone=zone)


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _cs_determinant(result: critical_speed.CriticalSpeedEstimate) -> CriticalSpeedDeterminant:
    """The ``critical_speed`` entry: the estimator's result mapped field by field to the served
    schema, so a field the schema does not list (D''s standard error) is never served.

    A fitted figure that is not finite (the estimator already withholds one) is served as
    ``estimate_not_finite`` with the estimate, D' and the fit figures null, never as a value JSON
    cannot carry; a stretch distance or pace that is not finite is served null. A run name or tag
    that is not text (only a write from outside the API could leave one) is served null. The
    stretches, the exclusions and the parameters are served whatever the outcome."""
    figures = (
        result.cs_s_per_km,
        result.interval_low_s_per_km,
        result.interval_high_s_per_km,
        result.d_prime_m,
        result.d_prime_low_m,
        result.d_prime_high_m,
        result.error_m_per_s,
        result.t_multiplier,
    )
    unavailable = result.unavailable
    if unavailable is None and not all(_finite_or_none(value) is not None for value in figures):
        unavailable = critical_speed.ESTIMATE_NOT_FINITE
    fitted = unavailable is None
    estimate = d_prime = None
    if fitted:
        estimate = {
            "value": result.cs_s_per_km,
            "unit": "s/km",
            "interval": {"low": result.interval_low_s_per_km, "high": result.interval_high_s_per_km},
            "confidence": result.label,
            "provisional": False,
        }
        d_prime = {"value_m": result.d_prime_m, "low_m": result.d_prime_low_m, "high_m": result.d_prime_high_m}
    stretches = [
        {
            "length_s": s.length_s,
            "distance_m": _finite_or_none(s.distance_m),
            "pace_s_per_km": _finite_or_none(s.pace_s_per_km),
            "session_id": s.session_id,
            "start_time": s.start_time,
            "activity_tag": _text_or_none(s.activity_tag),
            "name": _text_or_none(s.run_name),
            "duration_s": _finite_or_none(s.run_duration_s),
            "drop_reason": s.drop_reason,
            "beaten_by_s": s.beaten_by_s,
        }
        for s in result.stretches
    ]
    excluded = [
        {"session_id": e.session_id, "start_time": e.start_time, "reason": e.reason, "source": e.source}
        for e in result.excluded
    ]
    excess_served = unavailable in (None, critical_speed.LONGEST_FAR_OFF)
    return CriticalSpeedDeterminant(
        name="critical_speed",
        estimate=estimate,
        unavailable=unavailable,
        trend={"direction": "unknown", "rate": None},
        d_prime=d_prime,
        d_prime_not_positive=result.d_prime_not_positive if fitted else None,
        label_held_at_medium=result.label_held_at_medium if fitted else None,
        error_m_per_s=result.error_m_per_s if fitted else None,
        t_multiplier=result.t_multiplier if fitted else None,
        far_off_excess_s_per_km=_finite_or_none(result.far_off_excess_s_per_km) if excess_served else None,
        stretches=stretches,
        excluded=excluded,
        parameters=dict(result.parameters),
    )


# ---------------------------------------------------------------------------
# /episodes (F035)
#
# The athlete's breakdown episodes: create, read, list, replace and delete
# (F035 reference sections 1 and 3). Each write is db's own short BEGIN
# IMMEDIATE with now from _utcnow. An id no row can have (outside SQLite's
# 64-bit range) is a 404 before the store is read, as on the hr-history delete.
# ---------------------------------------------------------------------------
from runcoach_api.schemas import Episode, EpisodeInput, EpisodeList

_EPISODE_NOT_FOUND = {404: {"description": "No episode has that episode_id; nothing is changed"}}


def _episode_id_storable(episode_id: int) -> bool:
    """Whether ``episode_id`` fits SQLite's 64-bit integer; no row has an id outside it."""
    return -(2**63) <= episode_id < 2**63


def _episode_fields(body: EpisodeInput) -> dict:
    """The body's entered fields as stored text: enums as their strings, absent fields null."""
    return body.model_dump(mode="json")


def _refuse_episode_dates(body: EpisodeInput) -> None:
    """Raise a 422 when the body's dates are out of order or after today (F035 reference section
    2), after the schema checks and before any write. Today is ``_utcnow`` in ``athlete_timezone``.
    When several apply, the first in the table's order is served: ``rebuild_start`` before
    ``first_day``; ``back_to_normal`` before ``rebuild_start`` (or before ``first_day`` when
    ``rebuild_start`` is null); then a date after today, ``first_day``, ``rebuild_start``,
    ``back_to_normal`` in that order."""
    first_day = datetime.date.fromisoformat(body.first_day)
    rebuild_start = None if body.rebuild_start is None else datetime.date.fromisoformat(body.rebuild_start)
    back_to_normal = None if body.back_to_normal is None else datetime.date.fromisoformat(body.back_to_normal)
    if rebuild_start is not None and rebuild_start < first_day:
        raise _body_validation_error(
            ("rebuild_start",),
            f"rebuild_start {rebuild_start.isoformat()} is before first_day {first_day.isoformat()}",
            body.rebuild_start,
        )
    if back_to_normal is not None:
        earlier_name, earlier = ("rebuild_start", rebuild_start) if rebuild_start is not None else ("first_day", first_day)
        if back_to_normal < earlier:
            raise _body_validation_error(
                ("back_to_normal",),
                f"back_to_normal {back_to_normal.isoformat()} is before {earlier_name} {earlier.isoformat()}",
                body.back_to_normal,
            )
    zone = ZoneInfo(db._load_config_cached().athlete_timezone)
    today = _utcnow().astimezone(zone).date()
    for field, day, value in (
        ("first_day", first_day, body.first_day),
        ("rebuild_start", rebuild_start, body.rebuild_start),
        ("back_to_normal", back_to_normal, body.back_to_normal),
    ):
        if day is not None and day > today:
            raise _body_validation_error(
                (field,), f"{field} {day.isoformat()} is after today {today.isoformat()} in {zone.key}", value
            )


@app.get("/episodes", response_model=EpisodeList, operation_id="listEpisodes", tags=["Episodes"])
def list_episodes() -> EpisodeList:
    """Every episode, by ``first_day``, then ``episode_id``. Nothing is written."""
    conn = db.get_connection()
    try:
        return EpisodeList(episodes=[Episode(**row) for row in db.list_episodes(conn)])
    finally:
        conn.close()


@app.post("/episodes", response_model=Episode, status_code=201, operation_id="createEpisode", tags=["Episodes"])
def create_episode(body: EpisodeInput) -> Episode:
    """Store one episode (201) with ``created_at`` and ``updated_at`` now; an absent optional field
    is stored null and an absent note "". A body the schema refuses, or whose dates are out of order
    or after today, is a 422 and nothing is stored."""
    _refuse_episode_dates(body)
    now = _utcnow().isoformat()
    conn = db.get_connection()
    try:
        row = db.create_episode(conn, _episode_fields(body), now=now)
    finally:
        conn.close()
    return Episode(**row)


# GET /episodes/suggestions is registered above the {episode_id} routes:
# Starlette matches routes in registration order, and a literal segment
# registered after {episode_id} would be parsed as an id (422).
from runcoach_api.metrics import episode_suggestions as _episode_suggestions
from runcoach_api.schemas import EpisodeSuggestions

_SINCE_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _query_since(value: str | None, name: str = "since") -> datetime.date | None:
    """The query parameter ``name`` as a date: a ``YYYY-MM-DD`` calendar date, else a
    ``RequestValidationError`` on ``("query", name)``. A string, not a ``datetime.date`` parameter,
    because pydantic reads ``20210901`` as a Unix time."""
    if value is None:
        return None
    try:
        if not _SINCE_DATE.fullmatch(value):
            raise ValueError(f"{value!r} is not a YYYY-MM-DD date")
        return datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise RequestValidationError(
            [{"type": "value_error", "loc": ("query", name), "msg": f"Value error, {exc}", "input": value}]
        ) from exc


@app.get(
    "/episodes/suggestions",
    response_model=EpisodeSuggestions,
    operation_id="suggestEpisodes",
    tags=["Episodes"],
)
def suggest_episodes(
    since: str | None = Query(
        None,
        description="YYYY-MM-DD: serve only the candidates whose last_day is on or after it.",
        json_schema_extra={"format": "date"},
    ),
) -> EpisodeSuggestions:
    """The candidate breakdown spans from the stored Strava run notes and the gaps between run
    days (F035 reference section 4), in ``athlete_timezone``; a hit or gap that meets a stored
    episode's covered span (``first_day`` - 14 days to ``back_to_normal``, else ``rebuild_start``,
    else ``first_day``, + 14 days) is dropped before grouping. Computed on read from one snapshot
    of the store; nothing is written."""
    since_day = _query_since(since)
    zone = ZoneInfo(db._load_config_cached().athlete_timezone)
    conn = db.get_connection()
    try:
        inputs = db.read_episode_suggestion_inputs(conn)
    finally:
        conn.close()
    result = _episode_suggestions.suggest(inputs.strava_rows, inputs.run_rows, inputs.episodes, zone, since_day)
    return EpisodeSuggestions(
        candidates=[dataclasses.asdict(candidate) for candidate in result.candidates],
        strava_rows=result.strava_rows,
        notes_read=result.notes_read,
    )


@app.get(
    "/episodes/{episode_id}",
    response_model=Episode,
    operation_id="getEpisode",
    tags=["Episodes"],
    responses=_EPISODE_NOT_FOUND,
)
def get_episode(episode_id: int) -> Episode:
    """One episode; an unknown ``episode_id`` is a 404. Nothing is written."""
    row = None
    if _episode_id_storable(episode_id):
        conn = db.get_connection()
        try:
            row = db.read_episode(conn, episode_id)
        finally:
            conn.close()
    if row is None:
        raise HTTPException(404, f"episode {episode_id} not found")
    return Episode(**row)


@app.put(
    "/episodes/{episode_id}",
    response_model=Episode,
    operation_id="replaceEpisode",
    tags=["Episodes"],
    responses=_EPISODE_NOT_FOUND,
)
def replace_episode(episode_id: int, body: EpisodeInput) -> Episode:
    """Replace every entered field of one episode (a full replace: an absent or null optional field
    is stored null, the note ""), keeping ``created_at`` and setting ``updated_at`` to now. An
    unknown ``episode_id`` is a 404 and nothing is changed; dates out of order or after today are a
    422, checked before the id is looked up, and nothing is changed."""
    _refuse_episode_dates(body)
    row = None
    if _episode_id_storable(episode_id):
        now = _utcnow().isoformat()
        conn = db.get_connection()
        try:
            row = db.replace_episode(conn, episode_id, _episode_fields(body), now=now)
        finally:
            conn.close()
    if row is None:
        raise HTTPException(404, f"episode {episode_id} not found")
    return Episode(**row)


@app.delete(
    "/episodes/{episode_id}",
    status_code=204,
    response_class=Response,
    operation_id="deleteEpisode",
    tags=["Episodes"],
    responses=_EPISODE_NOT_FOUND,
)
def delete_episode(episode_id: int) -> Response:
    """Remove one episode (204); an unknown ``episode_id`` is a 404. Its id is never reused."""
    removed = False
    if _episode_id_storable(episode_id):
        conn = db.get_connection()
        try:
            removed = db.delete_episode(conn, episode_id)
        finally:
            conn.close()
    if not removed:
        raise HTTPException(404, f"episode {episode_id} not found")
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# GET /resting-hr (F036 reference section 5)
#
# Appended below the earlier routes, as the routes above are, so the lines
# cited by number stay in place. The rows are stored and shown; one decision reads them, the
# readiness check (F047), and besides it only the build-up report (F041). sqlite3, Query,
# RequestValidationError and _query_since are the blocks' above.
# ---------------------------------------------------------------------------
from runcoach_api.schemas import RestingHrList, RestingHrRow

# SQLite's words for a SELECT on a store that has no daily_resting_hr table.
_NO_RESTING_HR_TABLE = "no such table: daily_resting_hr"


@app.get(
    "/resting-hr",
    response_model=RestingHrList,
    operation_id="listRestingHr",
    tags=["Resting HR"],
)
def list_resting_hr(
    since: str | None = Query(
        None,
        description="YYYY-MM-DD: serve only the rows whose day is on or after it.",
        json_schema_extra={"format": "date"},
    ),
    until: str | None = Query(
        None,
        description="YYYY-MM-DD: serve only the rows whose day is on or before it.",
        json_schema_extra={"format": "date"},
    ),
) -> RestingHrList:
    """The stored daily resting heart rate rows (F036 reference section 5): one row per local day
    and watch, ordered by ``day`` then ``watch_serial``, every one in one reply. ``since`` and
    ``until`` bound ``day`` and are both inclusive. A range or a store with no row serves an empty
    ``rows``; nothing is written.

    The two figures are Garmin's own, as the watch wrote them: stored and shown, and read only by
    GET /readiness, for its resting HR signal, and by GET /metrics/buildups, which nothing reads. A
    ``not_final`` row is a reading from before the day closed; it is replaced when the closing reading
    arrives. A day whose closing reading never arrives (no file holds it, or the file is damaged) stays
    ``not_final`` for good, as eight days of the account export do.

    Two limits for a reader of the rows. A row is dated by the watch's own clock, while runs are
    dated by the configured time zone (``athlete_timezone``), so on any day the watch's clock is in
    another zone (the row's ``utc_offset_s`` differs from that zone's offset), the whole of a trip
    and not only the day of travel, the two calendars can differ by a day. And the level steps down
    across the watch change, so compare within one ``watch_serial``, not across the two.

    A ``since`` or ``until`` that is not a ``YYYY-MM-DD`` calendar date is a 422 on that
    parameter; ``since`` after ``until`` is a 422 on ``since``."""
    since_day = _query_since(since)
    until_day = _query_since(until, "until")
    if since_day is not None and until_day is not None and since_day > until_day:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("query", "since"),
                    "msg": f"Value error, since {since} is after until {until}",
                    "input": since,
                }
            ]
        )
    conn = db.get_connection()
    try:
        try:
            stored = db.list_resting_hr(conn, since_day, until_day)
        except sqlite3.OperationalError as exc:
            # A store the start-up step never ran on has no table: no rows, and none is made here.
            if _NO_RESTING_HR_TABLE not in str(exc):
                raise
            stored = []
    finally:
        conn.close()
    return RestingHrList(
        rows=[RestingHrRow(**{name: row[name] for name in RestingHrRow.model_fields}) for row in stored]
    )


# ---------------------------------------------------------------------------
# POST /sessions/{session_id}/response/recompute (F037 reference section 8)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place.
# ---------------------------------------------------------------------------
import logging

from runcoach_api.schemas import SessionResponseRow

_response_logger = logging.getLogger(__name__)


def _session_response_reply(session_id: str, body: dict) -> SessionResponseRow:
    """The saved body as served: the band minutes left out and ``decoupling_pct`` rounded to 0.1
    by Python's ``round`` (reference section 6)."""
    decoupling = body["decoupling_pct"]
    return SessionResponseRow(
        session_id=session_id,
        rules_version=body["rules_version"],
        status=body["status"],
        steady_minutes=body["steady_minutes"],
        band_minutes=body["band_minutes"],
        decoupling_pct=None if decoupling is None else round(decoupling, 1),
        decoupling_unavailable=body["decoupling_unavailable"],
    )


@app.post(
    "/sessions/{session_id}/response/recompute",
    response_model=SessionResponseRow,
    operation_id="recomputeSessionResponse",
    tags=["State & Metrics"],
    responses={
        404: {"description": "No stored session has that session_id"},
        422: {"description": "The session is not a run; the detail names its sport"},
        500: {"description": "The summary could not be recomputed; the detail names the session, the saved row is kept"},
    },
)
def recompute_session_response(session_id: str) -> SessionResponseRow:
    """Recompute the running session's steady-stretch response summary and replace its saved row
    (F037 AC9, reference section 8), returning the new row: ``session_id``, ``rules_version``,
    ``status``, ``steady_minutes``, ``band_minutes``, ``decoupling_pct`` (rounded to 0.1) and
    ``decoupling_unavailable``. The band minutes are saved but not served. A session with no saved
    row gets one; a row saved under older rules is replaced at the current ones.

    ``db.recompute_session_response`` computes and writes in one transaction. An unknown
    ``session_id`` is a 404, writing nothing, and so is a session deleted while the recompute
    runs. A session that is not a run is a 422 whose detail names its sport, writing nothing: this
    differs from the load recompute, which answers 200 for a non-running session, because the fill
    walks running sessions only. Any other fault is a 500 whose detail names the session; the
    transaction is rolled back, so the saved row is kept."""
    conn = db.get_connection()
    try:
        try:
            body = db.recompute_session_response(conn, session_id)
        except db.SessionNotRunning as exc:
            stored = db.read_session_response_inputs(conn, session_id)
            if stored is None:
                # Deleted between the rolled-back recompute and this read: a session that is not
                # stored, so the unknown-session 404.
                raise HTTPException(404, f"session {session_id} not found") from exc
            raise HTTPException(
                422,
                f"session {session_id} is not a run (sport: {stored['sport']}): "
                "only running sessions have a response summary",
            ) from exc
        except Exception as exc:
            _response_logger.exception("session %s: response summary not recomputed", session_id)
            raise HTTPException(
                500,
                f"session {session_id}: the response summary could not be recomputed ({type(exc).__name__}: {exc}); "
                "its saved row is kept",
            ) from exc
    finally:
        conn.close()
    if body is None:
        raise HTTPException(404, f"session {session_id} not found")
    return _session_response_reply(session_id, body)


# ---------------------------------------------------------------------------
# GET /metrics/response (F037 reference sections 6 and 8)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place. Query,
# RequestValidationError, _query_since, _today_in and _midnight_utc are the
# blocks' above.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import response_weeks as _response_weeks
from runcoach_api.metrics import steady_response as _steady_response
from runcoach_api.schemas import ResponseMetrics


def _response_window(first: datetime.date, last: datetime.date) -> tuple[str, str]:
    """The UTC read window around the local days ``first`` to ``last``, widened by a day each side
    (a local day lies within a day of its UTC date in any zone), as the stored text compares:
    ``isoformat()`` of aware UTC midnights. A bound that would run off the calendar stays at its
    day, which is then the calendar's own edge."""
    day = datetime.timedelta(days=1)
    low = first - day if first > datetime.date.min else first
    try:
        high = last + 2 * day
    except OverflowError:
        high = datetime.date.max
    return _midnight_utc(low).isoformat(), _midnight_utc(high).isoformat()


def _response_riegel_factory(
    instant: datetime.datetime, zone: ZoneInfo, today: datetime.date, charts: list[load_chart.LoadChart]
) -> Callable[[list], Callable[[dict], bool]]:
    """The factory ``db.read_response_inputs`` calls on the snapshot's saved load rows (F043
    reference section 2 item 3): it builds the load chart to ``today`` (``load_chart.build_chart``,
    as ``_riegel_at`` does), appends it to ``charts`` and returns the Riegel predicate bound to the
    instant, the chart's fitness lookup and the zone. A chart that cannot be built raises its own
    ``ValueError``, which the reader carries as ``riegel_error`` (the population b), not a 500."""

    def make_needs_features(load_rows: list) -> Callable[[dict], bool]:
        chart = load_chart.build_chart(load_rows, zone, today)
        charts.append(chart)
        return functools.partial(riegel_b.needs_features, instant=instant, fitness=_riegel_fitness(chart), zone=zone)

    return make_needs_features


def _response_riegel_entry(
    riegel_rows: list[dict], instant: datetime.datetime, chart: load_chart.LoadChart, zone: ZoneInfo
) -> riegel_b.RiegelEstimate:
    """The ``riegel_exponent`` entry at ``instant`` from the snapshot's Riegel rows, screened against
    the chart's fitness lookup: the estimate ``_riegel_at`` builds for ``GET /state``."""
    return riegel_b.estimate(riegel_rows, instant, _riegel_fitness(chart), zone)


def _response_b(
    inputs: db.ResponseInputs, charts: list[load_chart.LoadChart], instant: datetime.datetime, zone: ZoneInfo
) -> tuple[float, str, str | None]:
    """The one b this read converts every race with (F043 reference section 2 item 3, R7 and R8):
    ``threshold_pace.choose_b`` on the riegel entry built from the same snapshot. No entry (the
    snapshot's Riegel half carried an ordinary fault, or building the entry raised one) is
    ``b_unavailable``, so 1.06; a store fault propagates (F038 ruling R6's split). Returns
    ``choose_b``'s ``(b, b_source, b_fallback_reason)``, so the route serves the b and its reason."""
    entry: riegel_b.RiegelEstimate | None = None
    if inputs.riegel_error is None and charts:
        try:
            entry = _response_riegel_entry(inputs.riegel_rows, instant, charts[0], zone)
        except Exception as exc:
            if db._is_store_fault(exc):
                raise
            entry = None
    return threshold_pace.choose_b(entry)


@app.get(
    "/metrics/response",
    response_model=ResponseMetrics,
    operation_id="getResponseMetrics",
    tags=["State & Metrics"],
    responses={
        422: {
            "description": "A malformed or unreal date, to before from, a from after this week, a range over "
            "260 weeks or a range that runs off the calendar; the detail names the parameter"
        }
    },
)
def get_response_metrics(
    from_: str | None = Query(
        None,
        alias="from",
        description="YYYY-MM-DD, a local date: the range starts on the Monday of its week.",
        json_schema_extra={"format": "date"},
    ),
    to: str | None = Query(
        None,
        description="YYYY-MM-DD, a local date: the range ends on the Sunday of its week.",
        json_schema_extra={"format": "date"},
    ),
) -> ResponseMetrics:
    """The weekly heart rate and efficiency at a fixed easy-steady pace, and per-run decoupling,
    from the saved steady-stretch response rows (F037 reference sections 6 and 8).

    The band is 4:45-5:15/km hill-adjusted (GAP). A steady minute is a one-minute block from minute
    10 on whose hill-adjusted pace is within 5 % of the minutes either side and whose steepest grade
    is 3 % or less; no more than a fifth of it (20 %) is ungraded, and the minutes either side are in
    its chain: no block or segment was dropped between them (a GPS gap or a stretch without heart
    rate drops one; a pause that falls exactly between two minutes drops nothing). Values need 1 Hz
    runs recorded with a chest strap.

    ``from`` and ``to`` are local dates in ``athlete_timezone``, each snapped to its Monday-to-Sunday
    week; with neither, the 26 weeks ending with this week; with only ``from``, through this week;
    with only ``to``, the 26 weeks ending with its week. A malformed or unreal date is a 422 on its
    parameter; ``to`` before ``from`` is a 422 on ``from``; more than 260 weeks is a 422 on ``to``
    when given, else on ``from``. With only ``from``, a ``from`` after this week is a 422 on
    ``from``; a range that runs off the calendar is a 422 on the parameter an over-long range
    names.

    ``weeks`` (oldest first) holds the band minutes, the runs and the steady minutes, and with 10 or
    more band minutes the median heart rate and efficiency of those minutes, each served null when
    a minute's saved value for it is not a finite number (only a write from outside the API stores
    one; ``response_weeks`` screens them, and the request does not fail); ``runs`` holds each
    computed run with band or tied minutes and its decoupling; ``counts`` holds each saved status,
    ``not_saved`` (a run with no saved row) and ``older_rules`` (a row saved under older rules,
    still served). ``not_saved`` and ``older_rules`` are repaired by ``runcoach response fill``. A
    store last opened before the table existed counts every run ``not_saved``. Each week's
    ``reason`` is null when its fixed-band values are served, else ``{kind, runs}``: ``kind`` the
    first that holds of ``no_running``, ``not_saved``, ``no_strap_1hz`` and ``too_few_minutes``,
    ``runs`` the count it names.

    Each week's ``tied`` is the same reading on a band tied to threshold pace (F038 reference
    sections 2 to 5), served beside the fixed band in ``tied_band``. The tied band is 80-88 % of the
    threshold speed known just before each run (its start less 1 microsecond). It needs a ``medium``
    or ``high`` threshold; a week without one says ``no_threshold`` or ``threshold_low``. An
    unreadable threshold leaves the fixed band served, every week ``threshold_unreadable`` and the
    error's message once in ``tied_unavailable``. A store fault (a locked or corrupt file, a full
    disk) fails the request. The two halves of the read differ on purpose: an ordinary SQLite error
    in the threshold half gives ``threshold_unreadable``, in the sessions half a 500 (ruling R6).

    The rows are read once per request, the running sessions and the threshold rows in one
    snapshot (``db.read_response_inputs``). Each run's threshold converts every race of 20 minutes
    to 2 hours to its 60-minute pace with one b for the whole read (F043 reference section 2 item
    3): ``threshold_pace.choose_b`` on the riegel entry built, as ``GET /state`` builds it, from the
    saved loads and the tagged races of that same snapshot (``_response_b``). The route serves that
    b as ``b_used`` and, when it is the population b (1.06), why in ``b_fallback_reason`` (the
    threshold entry's reasons); both are null when ``tied_unavailable`` is set. An ordinary fault
    reading or building that entry (a load chart that cannot be built, where ``GET /state`` fails)
    converts with the population b and serves ``b_unavailable``; a store fault fails the request.
    The read recomputes the session features of every threshold
    workout and every race the threshold or b reads, each at most once, on each request, so its
    cost grows with their number (about 0.3-0.4 s each on a fixture store); re-timed on 2026-12-03
    on a copy of the athlete's store, the route took 6.9-7.9 s per read, against 6.7-6.9 s with the
    b read switched off on the same machine at the same time, inside the CLI's 30 s list timeout.
    Computed on read; nothing is written. ``GET /state``'s ``running_economy`` entry reads the weekly
    EF of the fixed band, and the build-up report (``GET /metrics/buildups``) reads the weekly HR
    and EF of the fixed band; nothing reads either for a decision."""
    from_day = _query_since(from_, "from")
    to_day = _query_since(to, "to")
    config = db._load_config_cached()
    zone = ZoneInfo(config.athlete_timezone)
    now = _utcnow()
    today = now.astimezone(zone).date()
    try:
        first, last = _response_weeks.resolve_range(from_day, to_day, today)
    except _response_weeks.RangeError as exc:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("query", exc.param),
                    "msg": f"Value error, {exc.message}",
                    "input": from_ if exc.param == "from" else to,
                }
            ]
        ) from exc
    first_utc, last_utc = _response_window(first, last)
    charts: list[load_chart.LoadChart] = []
    conn = db.get_connection()
    try:
        # A store last opened before this feature has no table: db reads every run not saved.
        inputs = db.read_response_inputs(
            conn,
            first_utc,
            last_utc,
            config.threshold_workout_names,
            _response_riegel_factory(now, zone, today, charts),
        )
    finally:
        conn.close()
    tied_unavailable = inputs.threshold_error
    thresholds: dict[str, _response_weeks.RunThreshold] = {}
    b_used: float | None = None
    b_fallback_reason: str | None = None
    if tied_unavailable is None:
        try:
            b_used, _b_source, b_fallback_reason = _response_b(inputs, charts, now, zone)
            thresholds = _response_weeks.run_thresholds(
                inputs.sessions,
                inputs.threshold_rows,
                b_used,
                rules_version=_steady_response.RULES_VERSION,
            )
        except Exception as exc:
            # Ruling R6: an ordinary fault leaves the fixed band served; a store fault fails.
            if db._is_store_fault(exc):
                raise
            tied_unavailable = str(exc) or type(exc).__name__
            # No race was converted: no b is served.
            b_used, b_fallback_reason = None, None
    reply = _response_weeks.weekly(
        inputs.sessions,
        zone,
        first,
        last,
        rules_version=_steady_response.RULES_VERSION,
        thresholds=thresholds,
        threshold_unreadable=tied_unavailable is not None,
    )
    for week in reply["weeks"]:  # A screened, non-finite median is served null (JSON carries none).
        week.update({k: _finite_or_none(week[k]) for k in _response_weeks.FIXED_MEDIANS})
    return ResponseMetrics(
        band={"from_s_km": _steady_response.BAND_FROM_S_KM, "to_s_km": _steady_response.BAND_TO_S_KM},
        rules_version=_steady_response.RULES_VERSION,
        tied_band={
            "from_fraction": _steady_response.TIED_FROM_FRACTION,
            "to_fraction": _steady_response.TIED_TO_FRACTION,
        },
        tied_unavailable=tied_unavailable,
        b_used=b_used,
        b_fallback_reason=b_fallback_reason,
        **reply,
    )


# ---------------------------------------------------------------------------
# Running economy for GET /state (F039 reference sections 2 to 5)
#
# Appended below the earlier routes, as the routes above are, so the lines
# cited by number stay in place. The level, the confidence and the trend are
# metrics.running_economy's, pure; the weekly EF is response_weeks.weekly's
# fixed band, over the rows _riegel_at's snapshot returns. Nothing reads the
# entry.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import running_economy as _running_economy
from runcoach_api.schemas import RunningEconomyDeterminant

#: The local weeks W-25 .. W0 whose running sessions the ``GET /state`` snapshot reads with their
#: saved rows; the economy entry reads the last ``running_economy.READ_WEEKS`` (W-13 .. W0).
STATE_RESPONSE_WEEKS = 26
ROWS_UNREADABLE = "rows_unreadable"


def _w0_monday(instant: datetime.datetime, zone: ZoneInfo) -> datetime.date:
    """The Monday of W0, the local Monday-to-Sunday week holding ``instant``'s local date; the
    calendar's first week (0001-01-01, a Monday) when that local date would fall before it (a UTC
    instant on the first day, read west of UTC), so such an ``as_of`` is never a 500."""
    try:
        local = instant.astimezone(zone).date()
    except OverflowError:
        return datetime.date.min
    return _response_weeks.week_monday(local)


def _weeks_before(monday: datetime.date, weeks: int) -> datetime.date:
    """The Monday ``weeks`` weeks before ``monday``, or the calendar's first day (0001-01-01, a
    Monday) when that runs off the calendar."""
    try:
        return monday - datetime.timedelta(weeks=weeks)
    except OverflowError:
        return datetime.date.min


def _state_response_window(instant: datetime.datetime, zone: ZoneInfo) -> tuple[str, str]:
    """The snapshot's ``response_window``: from the UTC midnight a day before W-25's Monday (a local
    day lies within a day of its UTC date in any zone; ``weekly`` drops what lies outside its weeks)
    to the instant itself, both as ``isoformat()`` of aware UTC datetimes, as the stored text
    compares. A run starting at the instant is read; one starting a microsecond later is not."""
    first = _weeks_before(_w0_monday(instant, zone), STATE_RESPONSE_WEEKS - 1)
    low, _ = _response_window(first, first)
    return low, instant.astimezone(datetime.UTC).isoformat()


def _weekly_ef(value: object) -> float | None:
    """A weekly EF as a float, None kept. ``response_weeks`` serves a week whose band minutes hold
    a value that is not a finite number (an integer beyond float range included, at any count) as
    NaN, so the entry reads it as not finite rather than failing the response; an integer too large
    for a float is read as infinite here too."""
    if value is None:
        return None
    try:
        return float(value)
    except OverflowError:
        return math.inf


def _economy_determinant(
    rows: list[dict], instant: datetime.datetime, zone: ZoneInfo
) -> RunningEconomyDeterminant:
    """The ``running_economy`` entry (F039 reference sections 2 to 5) at ``instant``.

    ``response_weeks.weekly`` reads the rows over the 14 local weeks W-13 .. W0 with an empty
    threshold map, so only its fixed-band fields are computed and no run's own band is read;
    its ``ValueError``, ``KeyError`` and ``TypeError`` (a saved row it cannot read: an unknown
    status, a band list and minute count that disagree, a key missing or of the wrong type, a
    body that is not an object) make this entry ``rows_unreadable``, with ``weeks`` empty and
    ``weeks_valued`` null, and touch no other entry. The 14 weekly EF values, oldest first, go to
    ``running_economy.economy``; weeks a range at the calendar's start does not hold are read as
    no value. A weekly EF that is not finite is served null in ``weeks`` (JSON cannot carry it)
    while the entry says ``estimate_not_finite``."""
    band = {"from_s_km": _steady_response.BAND_FROM_S_KM, "to_s_km": _steady_response.BAND_TO_S_KM}
    w0 = _w0_monday(instant, zone)
    first = _weeks_before(w0, _running_economy.READ_WEEKS - 1)
    last = w0 + datetime.timedelta(days=6)
    try:
        reply = _response_weeks.weekly(
            rows, zone, first, last, rules_version=_steady_response.RULES_VERSION, thresholds={}
        )
    except (ValueError, KeyError, TypeError):
        return RunningEconomyDeterminant(
            name="running_economy",
            estimate=None,
            unavailable=ROWS_UNREADABLE,
            trend={"direction": _running_economy.UNKNOWN, "change": None, "checks": [None] * 3},
            weeks_valued=None,
            weeks=[],
            band=band,
        )
    weeks = [(week["week_start"], _weekly_ef(week["ef"])) for week in reply["weeks"]]
    values = [ef for _, ef in weeks]
    result = _running_economy.economy([None] * (_running_economy.READ_WEEKS - len(values)) + values)
    estimate = None
    if result["value"] is not None:
        estimate = {"value": result["value"], "unit": "ef", "confidence": result["confidence"]}
    return RunningEconomyDeterminant(
        name="running_economy",
        estimate=estimate,
        unavailable=result["unavailable"],
        trend=result["trend"],
        weeks_valued=result["weeks_valued"],
        weeks=[{"week_start": start, "ef": _finite_or_none(ef)} for start, ef in weeks],
        band=band,
    )


# ---------------------------------------------------------------------------
# Durability for GET /state (F040 reference sections 3 to 5)
#
# Appended below the earlier routes, as the routes above are, so the lines
# cited by number stay in place. The window, the level, not_filled, the
# trend and the unavailable order are metrics.durability's, pure; the rows
# are the ones _riegel_at's snapshot returns for W-25 .. W0, each with its
# live race tag, timer and summary duration. Nothing reads the entry.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import durability as _durability
from runcoach_api.metrics.finite import finite as _finite
from runcoach_api.schemas import DurabilityDeterminant


def _durability_entry(rows: list[dict], instant: datetime.datetime, zone: ZoneInfo) -> dict:
    """``metrics.durability.durability`` over ``rows`` at ``instant``, or the entry of an empty
    store when ``instant``'s local date falls before the calendar (a UTC instant on 0001-01-01 read
    west of UTC): every run starting at or before such an instant has a local date before the
    calendar too, so none of them is in any week and the entry is the empty one, never a 500. A
    ``ValueError`` (a stored ``start_time`` with no offset, which the writer never produces) makes
    the entry ``rows_unreadable`` with nothing listed, and touches no other entry."""
    try:
        return _durability.durability(rows, zone, instant, rules_version=_steady_response.RULES_VERSION)
    except OverflowError:
        empty = {"unavailable": _durability.TOO_FEW_RUNS}
    except ValueError:
        empty = {"unavailable": ROWS_UNREADABLE}
    return {
        "estimate": None,
        "emerging": True,
        "not_filled": 0,
        "trend": {"direction": _durability.UNKNOWN, "change": None, "checks": [None] * _durability.TREND_CHECKS},
        "runs_counted": 0,
        "runs": [],
        **empty,
    }


def _durability_determinant(
    rows: list[dict], instant: datetime.datetime, zone: ZoneInfo
) -> DurabilityDeterminant:
    """The ``durability`` entry (F040 reference sections 3 to 5) at ``instant``.

    The rows are the running sessions starting in W-25 .. W0 up to ``instant`` with their saved
    body, live ``activity_tag``, ``timer_time_s`` and summary ``duration_s``
    (``db.read_state_inputs``' ``response_window``); ``metrics.durability`` reads them as they
    are, so a race tag changed since the last read moves a run in or out with no refill. Its
    unavailable order is ``rows_unreadable`` (a current-rules computed body of W-23 .. W0 whose
    ``fade`` is not an object or lacks a numeric ``fade_pct``), ``estimate_not_finite``,
    ``run_fill``, ``too_few_runs``. A run's ``fade_pct`` that is not finite (a stored NaN, an
    infinity, an int beyond float range) is served null in ``runs`` (JSON cannot carry it) while
    the entry says ``estimate_not_finite``; any other value, -0.0 included, is served as saved."""
    entry = _durability_entry(rows, instant, zone)
    estimate = entry["estimate"]
    if estimate is not None:
        estimate = {**estimate, "value": float(estimate["value"])}
    return DurabilityDeterminant(
        name="durability",
        estimate=estimate,
        emerging=entry["emerging"],
        unavailable=entry["unavailable"],
        not_filled=entry["not_filled"],
        trend=entry["trend"],
        runs_counted=entry["runs_counted"],
        runs=[
            {"session_id": run["session_id"], "start_time": run["start_time"], "fade_pct": _finite(run["fade_pct"])}
            for run in entry["runs"]
        ],
    )


# ---------------------------------------------------------------------------
# GET /metrics/buildups (F041 reference sections 2 to 6 and 8)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place. Query,
# RequestValidationError, _query_since, _today_in, load_chart, hrv_trend,
# _response_weeks, _steady_response and _finite are the blocks' above. The
# rules are the pure modules' (metrics.buildups, metrics.buildup_rows,
# metrics.buildup_events); the route reads one snapshot and wires them.
# Nothing reads the report.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import buildup_events as _buildup_events
from runcoach_api.metrics import buildup_rows as _buildup_rows
from runcoach_api.metrics import buildups as _buildups
from runcoach_api.schemas import BuildUps

#: The earliest default ``from``: the build-ups since 2019 (E011 ruling 2026-11-08).
BUILDUPS_DEFAULT_FROM = datetime.date(2019, 1, 1)
_EPISODE_DATES = ("first_day", "rebuild_start", "back_to_normal")


def _buildups_refusal(name: str, value: str | None, message: str) -> RequestValidationError:
    return RequestValidationError(
        [{"type": "value_error", "loc": ("query", name), "msg": f"Value error, {message}", "input": value}]
    )


def _episode_with_dates(episode: dict) -> dict:
    """A stored episode with its three date fields parsed from ``YYYY-MM-DD`` text to ``date``."""
    parsed = {
        key: None if episode[key] is None else datetime.date.fromisoformat(episode[key]) for key in _EPISODE_DATES
    }
    return {**episode, **parsed}


def _race_with_local_date(row: dict, zone: ZoneInfo) -> dict:
    """A race row dated by its start's local day in ``zone`` (the stored ``start_time`` is UTC, so a
    race late in the evening west of Greenwich is the next day in UTC)."""
    local_date, _instant = hrv_trend.local_day(row["session_id"], row["start_time"], zone)
    return {**row, "local_date": local_date}


def _served_race(race: dict) -> dict:
    """A listed race with each stored summary number served as a finite number or null."""
    return {**race, **{key: _finite(race[key]) for key in ("distance_m", "duration_s", "avg_heart_rate")}}


@app.get(
    "/metrics/buildups",
    response_model=BuildUps,
    operation_id="getBuildups",
    tags=["State & Metrics"],
    responses={
        422: {
            "description": "A malformed or unreal date, from after to, or to after the local today; the detail "
            "names the parameter and the dates"
        }
    },
)
def get_buildups(
    from_: str | None = Query(
        None,
        alias="from",
        description="YYYY-MM-DD, a local date: build-ups whose peak is on or after it. Defaults to the "
        "earlier of 2019-01-01 and to.",
        json_schema_extra={"format": "date"},
    ),
    to: str | None = Query(
        None,
        description="YYYY-MM-DD, a local date: build-ups whose start is on or before it. Defaults to the "
        "athlete's local today; after today is a 422.",
        json_schema_extra={"format": "date"},
    ),
) -> BuildUps:
    """Each training build-up with how far its load rose, its cost of work at 4:45-5:15/km, its
    resting heart rate, the races along the way and how it ended (F041 reference sections 2 to 6
    and 8).

    A build-up starts at the lowest CTL since the search began and qualifies when CTL is 10.0 or
    more above it; its peak is the highest CTL after that. A fall of 5.0 from the peak ends it unless
    CTL regains the peak within 21 days; a build-up with no confirmed fall, or a fall not yet past
    its 21 days, is ongoing (at most one). An episode whose back-to-normal day falls strictly
    between a build-up's start and peak, with its rebuild start before the peak, moves the start to
    that day (`cut_by`); a build-up lying wholly in a rebuild is not served. Days in the load chart's
    first 42 days (provisional) are not read.

    Build-ups are found over the whole history, so a build-up spanning ``from`` is served whole:
    those whose peak is on or after ``from`` and whose start is on or before ``to``, oldest first.
    ``to`` defaults to the local today in ``athlete_timezone`` and ``from`` to the earlier of
    2019-01-01 and ``to``. A malformed or unreal date is a 422 on its parameter; ``from`` after
    ``to`` is a 422 on ``from`` and ``to`` after today a 422 on ``to``, each naming the dates.

    The read is one snapshot (``db.read_buildup_inputs``): the load chart's rows, the saved
    response bodies of every running session, the resting heart rate rows, the episodes and the
    race-tagged runs' stored summaries and saved load bodies. The fixed-band weeks are one weekly
    reading over the whole history with no threshold (the tied band is never read). A session with
    no saved load row, or a weekly refusal, is a 500 with its message; a store fault fails the
    request. A race is dated by its start's local day. The races and the ``ended_by`` episodes of
    an ongoing build-up run to today (its ``through``); once it has ended, to the earlier of peak +
    28 days and the day before the next build-up's start, whether or not the reply lists it. No
    session feature is recomputed and no threshold reader runs: the effort label reads the threshold
    HR saved with each race's load. Load counts running only. Computed on read; nothing is written,
    and nothing reads the report."""
    from_day = _query_since(from_, "from")
    to_day = _query_since(to, "to")
    zone = ZoneInfo(db._load_config_cached().athlete_timezone)
    today = _today_in(zone)
    if to_day is None:
        to_day = today
    elif to_day > today:
        raise _buildups_refusal(
            "to", to, f"'to' ({to_day.isoformat()}) is after today ({today.isoformat()}) in the athlete's timezone"
        )
    if from_day is None:
        from_day = min(BUILDUPS_DEFAULT_FROM, to_day)
    elif from_day > to_day:
        raise _buildups_refusal(
            "from", from_, f"'from' ({from_day.isoformat()}) is after 'to' ({to_day.isoformat()})"
        )

    conn = db.get_connection()
    try:
        inputs = db.read_buildup_inputs(conn)
    finally:
        conn.close()

    try:
        chart = load_chart.build_chart(inputs["load_rows"], zone, today)
    except ValueError as exc:
        raise HTTPException(500, str(exc)) from exc

    episodes = [_episode_with_dates(episode) for episode in inputs["episodes"]]
    settled_days = [(day.date, day.ctl) for day in chart.days if not day.provisional]
    finding = _buildups.find(settled_days, today, episodes)
    found = finding.buildups

    weeks: list = []
    if chart.days:
        first_monday = _response_weeks.week_monday(chart.days[0].date)
        last_sunday = _response_weeks.week_monday(today) + datetime.timedelta(days=6)
        try:
            weeks = _response_weeks.weekly(
                inputs["response_sessions"], zone, first_monday, last_sunday, rules_version=_steady_response.RULES_VERSION
            )["weeks"]
        except (ValueError, TypeError) as exc:
            raise HTTPException(500, str(exc)) from exc

    races = [_race_with_local_date(row, zone) for row in inputs["races"]]
    rows_in_store = len(inputs["resting_hr"])
    served = []
    for index, buildup in enumerate(found):
        if buildup.peak < from_day or buildup.start > to_day:
            continue
        # The next build-up's (cut) start, listed or not; one dropped as wholly in a rebuild clamps nothing.
        next_start = found[index + 1].start if index + 1 < len(found) else None
        # Ongoing: up to today (the athlete's ruling of 2026-11-26); ended: the 28-day window.
        end = buildup.through if buildup.ongoing else _buildup_events.window_end(buildup.peak, next_start)
        served.append(
            {
                "start": buildup.start,
                "peak": buildup.peak,
                "ongoing": buildup.ongoing,
                "through": buildup.through,
                "ctl_start": buildup.ctl_start,
                "ctl_peak": buildup.ctl_peak,
                "ctl_today": buildup.ctl_today,
                **_buildup_rows.load_fields(chart.days, buildup.start, buildup.peak),
                "cost_of_work": _buildup_rows.cost_of_work(weeks, buildup.start, buildup.peak),
                "resting_hr": _buildup_rows.resting_hr(inputs["resting_hr"], buildup.start, buildup.peak, rows_in_store),
                "races": [_served_race(race) for race in _buildup_events.races(races, buildup.start, end)],
                "cut_by": buildup.cut_by,
                "rebuild_end_not_recorded": buildup.rebuild_end_not_recorded,
                "during": _buildup_events.during(episodes, buildup.start, buildup.peak),
                "ended_by": _buildup_events.ended_by(episodes, buildup.peak, end),
            }
        )
    return BuildUps(
        buildups=served,
        # A store with no running day has no provisional span to lie in.
        history_provisional=bool(chart.days) and finding.history_provisional,
        episodes_recorded=len(inputs["episodes"]),
        resting_hr_rows=rows_in_store,
    )


# ---------------------------------------------------------------------------
# GET /paces (F044)
#
# Appended below the earlier routes with its own imports, so the lines cited
# by number above stay in place. Read-only and computed on read: one read
# connection gives b and the chart (_riegel_at, critical speed never read),
# threshold pace as GET /state builds it, the race line from F029's efforts,
# the active goal as GET /goal reads it and the latest Garmin step targets;
# metrics.paces resolves the zones and rows. Nothing is stored.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import paces as _paces
from runcoach_api.schemas import GarminPaceTarget, PaceAnchor, PacesResponse, PaceTypeRow, PaceZone, SourceRace

_RACE_LINE_DISTANCES_M = (1609.344, 3000.0, 5000.0)
"""The race line is read at the mile, 3 km and 5 km (F044 Q3); 5000 m is the anchor's value."""


def _session_distance(at: RiegelAt, session_id: str) -> float | None:
    """A race's stored distance: the F029 effort's, else its Riegel row's summary ``distance_m``."""
    for effort in at.estimate.efforts:
        if effort.session_id == session_id and effort.distance_m is not None:
            return finite(effort.distance_m)
    for row in at.riegel_rows:
        if row["session_id"] == session_id:
            summary = row.get("summary")
            if isinstance(summary, str):
                try:
                    summary = json.loads(summary)
                except ValueError:
                    return None
            return finite(summary.get("distance_m")) if isinstance(summary, dict) else None
    return None


def _source_race(efforts, at: RiegelAt, zone: ZoneInfo) -> SourceRace | None:
    """The most recent of ``efforts`` by start time: its local day in ``zone``, its stored distance
    and its timer time; null without an effort or a finite distance and time."""
    if not efforts:
        return None
    latest = max(efforts, key=lambda e: (e.start_time, e.session_id))
    distance = _session_distance(at, latest.session_id)
    time_s = finite(latest.duration_s)
    if distance is None or time_s is None:
        return None
    return SourceRace(date=latest.start_time.astimezone(zone).date(), distance_m=distance, time_s=time_s)


def _race_line(at: RiegelAt) -> _paces.RaceLine | None:
    """The race line at the mile, 3 km and 5 km from ``pace_target.project`` over F029's efforts,
    labelled by the served ``riegel_exponent`` label; null when b is not served or any projection
    is unavailable or not finite."""
    estimate = at.estimate
    if estimate.unavailable is not None or estimate.confidence is None:
        return None
    races = [pace_target.Race.from_effort(effort) for effort in estimate.efforts]
    line = []
    for distance_m in _RACE_LINE_DISTANCES_M:
        pace = finite(pace_target.project(races, estimate, distance_m).pace_s_per_km)
        if pace is None:
            return None
        line.append(pace)
    return _paces.RaceLine(line[0], line[1], line[2], estimate.confidence)


def _goal_anchor(
    conn: sqlite3.Connection, at: RiegelAt, instant: datetime.datetime, zone: ZoneInfo, today: datetime.date
) -> tuple[_paces.Anchor | None, str, bool]:
    """The race-pace anchor, the reason it is missing and whether its value is the goal's target
    time (athlete ruling 3, 2026-12-16): the active goal read as ``GET /goal`` reads it; none, or
    ``completed`` (its race date before ``today``): ``no_goal``. With a target time, target time
    over distance, else the projected finish pace; labelled by the projection's label, ``low`` when
    only a target time is there. No target time and no projected pace: ``no_race_line``."""
    row = db.read_active_goal(conn)
    if row is None or datetime.date.fromisoformat(row["race_date"]) < today:
        return None, _paces.NO_GOAL, False
    race = GoalRace(date=row["race_date"], distance_m=row["distance_m"], name=row["name"])
    course = None if row["course_id"] is None else db.read_course(conn, row["course_id"])
    names = db.read_session_names(conn, [effort.session_id for effort in at.estimate.efforts])
    target = _pace_target(
        at, instant, zone, race, row["target_time_s"], names, _fitness_now(at.chart, today), course
    )
    label = None if target.confidence is None else target.confidence.label
    from_target = row["target_time_s"] is not None
    if from_target:
        value = row["target_time_s"] / (row["distance_m"] / 1000)
        label = label or "low"
    elif target.avg_pace_s_per_km is not None:
        value = target.avg_pace_s_per_km.value
    else:
        return None, _paces.NO_RACE_LINE, False
    return _paces.Anchor("goal_race_pace", value, label, None), _paces.NO_GOAL, from_target


def _garmin_targets(conn: sqlite3.Connection, zone: ZoneInfo) -> dict[str, _paces.Garmin]:
    """The latest Garmin step target per mapped workout name, display only: the fast end
    ``1000 / target_high``, the slow end ``1000 / target_low``, dated by the session's stored UTC
    start converted to its local day in ``zone``."""
    fastest = [name for name, row_type in _paces.GARMIN_TYPES.items() if row_type in _paces.FASTEST_STEP_TYPES]
    stored = db.read_latest_step_targets(conn, _paces.GARMIN_TYPES, fastest=fastest)
    return {
        name: _paces.Garmin(
            low_s_per_km=1000 / high,
            high_s_per_km=1000 / low,
            date=datetime.datetime.fromisoformat(start_time).astimezone(zone).date(),
            workout_name=name,
        )
        for name, (_session_id, start_time, low, high) in stored.items()
    }


def _served_row(row: _paces.Row) -> PaceTypeRow:
    garmin = None
    if row.garmin is not None:
        garmin = GarminPaceTarget(**dataclasses.asdict(row.garmin))
    fields = dataclasses.asdict(row)
    fields["garmin"] = garmin
    return PaceTypeRow(**fields)


def _served_anchor(name: str, anchor: _paces.Anchor | None, source: SourceRace | None) -> PaceAnchor:
    if anchor is None:
        return PaceAnchor(name=name, value_s_per_km=None, confidence=None, source_race=None)
    return PaceAnchor(
        name=name, value_s_per_km=anchor.value_s_per_km, confidence=anchor.confidence, source_race=source
    )


def _resolved_paces(
    conn: sqlite3.Connection, instant: datetime.datetime, zone: ZoneInfo, today: datetime.date
) -> tuple[_paces.Paces, list[PaceAnchor]]:
    """Today's resolved paces and the three served anchors, as ``GET /paces`` serves them.

    Reads b and the load chart through ``_riegel_at``, the goal through ``_goal_anchor`` and the
    Garmin targets on ``conn``; the caller owns and closes the connection. One b per read, as
    ``GET /state`` converts every race with the b it serves. Nothing is written.
    """
    at = _riegel_at(conn, instant, zone, today)
    goal, goal_reason, goal_from_target = _goal_anchor(conn, at, instant, zone, today)
    garmin = _garmin_targets(conn, zone)

    b = threshold_pace.choose_b(at.estimate)
    result = threshold_pace.estimate(at.threshold_rows, instant, b[0])
    determinant = _threshold_determinant(result, at.threshold_unreadable, b)
    threshold = None
    if determinant.unavailable is None:
        threshold = _paces.Anchor("threshold_pace", result.value, result.confidence, None)
    race_line = _race_line(at)
    race_source = _source_race(at.estimate.efforts, at, zone)

    resolved = _paces.resolve(threshold, race_line, goal, garmin, goal_reason)
    line_anchor = None
    if race_line is not None:
        line_anchor = _paces.Anchor("race_line", race_line.k5_s_per_km, race_line.confidence, None)
    anchors = [
        _served_anchor("threshold_pace", threshold, _source_race(result.efforts, at, zone)),
        _served_anchor("race_line", line_anchor, race_source),
        _served_anchor("goal_race_pace", goal, None if goal_from_target else race_source),
    ]
    return resolved, anchors


@app.get(
    "/paces",
    response_model=PacesResponse,
    operation_id="getPaces",
    tags=["State & Metrics"],
    responses={500: {"description": "The load chart could not be built; the detail is the chart's message"}},
)
def get_paces() -> PacesResponse:
    """Today's training paces (F044): the three zones and one row per workout type from the current
    anchors, with Garmin Coach's latest target beside each type, display only.

    The clock is read once. One read connection gives b and the load chart through ``_riegel_at``
    (critical speed is never read); threshold pace is ``threshold_pace.choose_b`` and
    ``threshold_pace.estimate`` exactly as ``GET /state`` builds it, and an entry
    ``_threshold_determinant`` serves unavailable (``estimate_not_finite`` included) is no anchor.
    The race line is ``pace_target.project`` at the mile, 3 km and 5 km over F029's efforts,
    labelled by the served ``riegel_exponent`` label; its anchor's value is the line at 5000 m. The
    goal is read as ``GET /goal`` reads it (``_goal_anchor``). Each anchor names the most recent
    effort behind it, its local day, distance and timer time; a goal anchor read from the goal's
    target time rests on no race and names none. ``db.read_latest_step_targets`` gives
    the Garmin targets (the fastest active step for speed and VO2max), dated by local day in
    ``athlete_timezone``. ``metrics.paces.resolve`` resolves the rows; a missing anchor makes its
    rows unavailable and the response is still 200. A load chart that cannot be built is a 500 with
    the chart's message, as on ``GET /state``. Nothing is written.
    """
    config = db._load_config_cached()
    zone = ZoneInfo(config.athlete_timezone)
    instant = _utcnow()
    today = instant.astimezone(zone).date()

    conn = db.get_connection()
    try:
        resolved, anchors = _resolved_paces(conn, instant, zone, today)
    finally:
        conn.close()
    return PacesResponse(
        as_of=instant,
        zones=[PaceZone(zone=n, slow_s_per_km=slow, fast_s_per_km=fast) for n, slow, fast in resolved.zones],
        types=[_served_row(row) for row in resolved.rows],
        anchors=anchors,
    )


# ---------------------------------------------------------------------------
# GET /workouts/shapes/{name} (F045)
#
# A named workout's step tree with each work step's pace read from the row
# GET /paces serves, through the same _resolved_paces. Read-only.
# ---------------------------------------------------------------------------

from runcoach_api.metrics import workouts as _workouts
from runcoach_api.schemas import (
    ShapeIntensity,
    ShapeKnobs,
    ShapeQuantity,
    ShapeStep,
    ShapeTarget,
    WorkoutShapeResponse,
)


def _served_step(step: _workouts.Step, anchor_type: str | None) -> ShapeStep:
    """One node of the step tree in spec/05 5.2 segment form, its role as ``resolve_shape`` gives it;
    a repeat node holds its children, with no quantity and no intensity."""
    if step.children:
        return ShapeStep(
            role=step.role,
            quantity=None,
            repeat=step.repeat,
            children=[_served_step(child, anchor_type) for child in step.children],
            intensity=None,
        )
    intensity = None
    if step.role == "work":
        target = None
        if step.fast_s_per_km is not None and step.slow_s_per_km is not None:
            target = ShapeTarget(fast_s_per_km=step.fast_s_per_km, slow_s_per_km=step.slow_s_per_km)
        intensity = ShapeIntensity(anchor_type=anchor_type, row=step.row, resolved_target=target)
    quantity = None if step.seconds is None else ShapeQuantity(kind="time", value=step.seconds)
    return ShapeStep(role=step.role, quantity=quantity, repeat=step.repeat, children=[], intensity=intensity)


@app.get(
    "/workouts/shapes/{name}",
    response_model=WorkoutShapeResponse,
    operation_id="getWorkoutShape",
    tags=["Workouts"],
    responses={
        404: {"description": "No workout shape has this name (tempo and vo2max are served)"},
        422: {"description": "A knob outside its range or not of this shape, or a date before today; "
              "the detail names it"},
        500: {"description": "The load chart could not be built; the detail is the chart's message"},
    },
)
def get_workout_shape(
    name: str,
    work_s: int | None = None,
    reps: int | None = None,
    rep_s: int | None = None,
    recovery_s: int | None = None,
    date: datetime.date | None = None,
) -> WorkoutShapeResponse:
    """A workout shape (F045, ``tempo`` or ``vo2max``) with its work steps at today's paces.

    The knobs are checked by ``metrics.workouts.check_knobs`` (an unknown name is a 404, a knob
    out of range or foreign to the shape a 422 naming the range). ``date``, a local day, may not be
    before today in ``athlete_timezone`` (422). The paces are ``GET /paces``'s rows, built by
    ``_resolved_paces`` on one read connection, and ``resolve_shape`` copies the shape's row
    unrounded onto each work step; an unavailable row makes the shape ``unavailable`` with the
    row's reason. ``anchors_line`` names the most recent source race among the anchors the
    shape's row rests on. Nothing is written.
    """
    # AC-3: knob ranges and past dates are refused before any read.
    knobs = _workouts.Knobs(work_s=work_s, reps=reps, rep_s=rep_s, recovery_s=recovery_s)
    try:
        _workouts.check_knobs(name, knobs)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"no workout shape named {name}") from None
    except _workouts.KnobError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    config = db._load_config_cached()
    zone = ZoneInfo(config.athlete_timezone)
    instant = _utcnow()
    today = instant.astimezone(zone).date()
    if date is not None and date < today:
        raise HTTPException(
            status_code=422, detail=f"date {date.isoformat()} is before today ({today.isoformat()})"
        )

    # AC-12: one read connection, closed in finally; nothing is written.
    conn = db.get_connection()
    try:
        resolved, anchors = _resolved_paces(conn, instant, zone, today)
    finally:
        conn.close()

    # AC-1, AC-2: the shape's steps at the served row's floats.
    shape = _workouts.resolve_shape(name, knobs, resolved)
    row = next(r for r in resolved.rows if r.type == _workouts.SHAPE_ROWS[name])
    sources = [a.source_race for a in anchors if a.name == row.anchor_type and a.source_race is not None]
    latest = max(sources, key=lambda s: s.date, default=None)
    line = _workouts.anchors_line(None if latest is None else (latest.distance_m, latest.date, latest.time_s))
    return WorkoutShapeResponse(
        name=shape.name,
        status=shape.status,
        reason=shape.reason,
        anchors_line=line,
        today=today,
        date=date,
        knobs=ShapeKnobs(**dataclasses.asdict(shape.knobs)),
        steps=[_served_step(step, row.anchor_type) for step in shape.steps],
    )


# ---------------------------------------------------------------------------
# POST /wellness (F047)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place.
# ---------------------------------------------------------------------------
from runcoach_api.schemas import WellnessDay, WellnessReport


@app.post(
    "/wellness",
    response_model=WellnessDay,
    operation_id="postWellness",
    tags=["Subjective"],
)
def post_wellness(report: WellnessReport) -> WellnessDay:
    """Store the morning's five answers for one local day (F047 AC-1) and return the stored day.

    ``day`` defaults to the athlete's local today in ``athlete_timezone`` (read as ``get_hrv_trend``
    reads it, through the ``_utcnow`` seam), never the machine's day. The POST replaces the day's
    row: an item it leaves out is stored as no answer (null). ``WellnessReport`` refuses an answer
    outside 1-5 with a 422 before any write; ``sleep_duration_h`` and ``illness_flag`` are accepted
    and not stored.
    """
    zone = ZoneInfo(db._load_config_cached().athlete_timezone)
    now = _utcnow().astimezone(zone)
    day = report.day if report.day is not None else now.date()
    answers = {item: getattr(report, item) for item in db.WELLNESS_ITEMS}
    answered_at = now.isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        db.persist_wellness(conn, day, answers, answered_at)
    finally:
        conn.close()
    return WellnessDay(day=day, answered_at=answered_at, **answers)


# ---------------------------------------------------------------------------
# GET /readiness (F047)
#
# Appended below the earlier routes with its own imports, as the routes
# above are, so the lines cited by number stay in place.
# ---------------------------------------------------------------------------
from typing import Literal

from runcoach_api.metrics import readiness as _readiness
from runcoach_api.metrics import readiness_signals as _readiness_signals
from runcoach_api.metrics.readiness_types import (
    FEEL_WINDOW_DAYS,
    RHR_WINDOW_DAYS,
    HrvSignal,
    RecoverySignal,
    WorkoutKind,
)
from runcoach_api.schemas import (
    ReadinessFeel,
    ReadinessHrv,
    ReadinessRecovery,
    ReadinessResponse,
    ReadinessRestingHr,
)

# The 28-day window of the day itself and of each of the two days before it.
_READINESS_RHR_READ_DAYS = RHR_WINDOW_DAYS + 2
# Runs started in the 4 local days before the judged one: 72 h is the longest recovery.
_READINESS_RUN_READ_DAYS = 4


def _readiness_hrv(day: datetime.date) -> HrvSignal:
    """The F005/F028 verdict for ``day`` as ``GET /metrics/hrv`` serves it; its day is the newest
    reading the 7-day window judged on (null when it judged on none)."""
    trend = get_hrv_trend(from_=day, to=day)
    newest = max((reading.date for reading in trend.included), default=None)
    return HrvSignal(verdict=trend.verdict, cause=trend.unavailable_reason, day=newest)


def _readiness_rhr_days(rows: list[dict]) -> tuple[dict[datetime.date, float], dict[datetime.date, str]]:
    """One Garmin day figure per local day: ``settled`` over ``not_final``, then the later
    ``reading_time`` (F036's first two rank steps), across every watch; and the watch that wrote it."""
    chosen: dict[datetime.date, dict] = {}
    for row in rows:
        if row["garmin_day_bpm"] is None:
            continue
        day = datetime.date.fromisoformat(row["day"])
        rank = (row["state"] == "settled", datetime.datetime.fromisoformat(row["reading_time"]))
        held = chosen.get(day)
        if held is None or rank > (
            held["state"] == "settled",
            datetime.datetime.fromisoformat(held["reading_time"]),
        ):
            chosen[day] = row
    return (
        {day: float(row["garmin_day_bpm"]) for day, row in chosen.items()},
        {day: row["watch"] for day, row in chosen.items()},
    )


def _local_iso(moment: datetime.datetime | None, zone: ZoneInfo) -> str | None:
    return None if moment is None else moment.astimezone(zone).isoformat()


def _utc_text(moment: datetime.datetime) -> str:
    """``moment`` in the stored ``start_time`` form, UTC with ``+00:00``."""
    return moment.astimezone(datetime.UTC).isoformat()


@app.get(
    "/readiness",
    response_model=ReadinessResponse,
    operation_id="getReadiness",
    tags=["Subjective"],
)
def get_readiness(
    day: datetime.date | None = Query(None),  # noqa: B008 -- FastAPI's parameter idiom
    workout: Literal["hard", "easy", "none", "unknown"] = Query(...),
) -> ReadinessResponse:
    """The morning readiness verdict for one local day (F047 AC-3 to AC-8, AC-13).

    ``day`` defaults to the athlete's local today in ``athlete_timezone`` (through the ``_utcnow``
    seam); a ``workout`` outside hard, easy, none and unknown is a 422. The four signals are read
    here and fused by ``metrics.readiness.fuse``: the HRV verdict as ``get_hrv_trend`` serves it, one
    Garmin resting HR per local day from ``daily_resting_hr``, the answers of the 42 days before and
    the run loads of the 4 days before. Recovery is judged at now for today and at the start of the
    judged local day otherwise, so a past day reads the same every time. Times are served in the
    configured zone with their offset. Nothing is written. A day whose read windows reach past the
    calendar's first or last day is a 422 naming ``day``.
    """
    zone = ZoneInfo(db._load_config_cached().athlete_timezone)
    now = _utcnow()
    today = now.astimezone(zone).date()
    if day is None:
        day = today
    try:
        return _judge_readiness(day, workout, zone, now, today)
    except (OverflowError, _ReadinessDayOutOfRange) as exc:
        # The read windows are ``date`` arithmetic around ``day`` (back through the HRV history, on to
        # the next day for runs); a day too close to either end of the calendar has no such window.
        raise HTTPException(
            422,
            f"'day' ({day.isoformat()}) is too close to the calendar's first or last day to have "
            "the readiness check's read windows",
        ) from exc


class _ReadinessDayOutOfRange(Exception):
    """``GET /metrics/hrv`` refused the judged day as too close to the calendar's origin."""


def _judge_readiness(
    day: datetime.date,
    workout: WorkoutKind,
    zone: ZoneInfo,
    now: datetime.datetime,
    today: datetime.date,
) -> ReadinessResponse:
    """The body of ``GET /readiness`` for ``day``; ``OverflowError`` or ``_ReadinessDayOutOfRange``
    when a read window leaves the calendar."""
    day_start = datetime.datetime.combine(day, datetime.time.min, tzinfo=zone)
    at = now if day == today else day_start
    runs_from = datetime.datetime.combine(
        day - datetime.timedelta(days=_READINESS_RUN_READ_DAYS), datetime.time.min, tzinfo=zone
    )
    runs_until = datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time.min, tzinfo=zone)

    try:
        hrv = _readiness_hrv(day)  # AC-8: an unavailable verdict keeps its cause
    except HTTPException as exc:
        if exc.status_code != 422:
            raise
        # The HRV route's 422 for a day near the calendar's origin names its own parameters.
        raise _ReadinessDayOutOfRange from exc
    conn = db.get_connection()
    try:
        rhr_rows = db.list_resting_hr(conn, day - datetime.timedelta(days=_READINESS_RHR_READ_DAYS), day)
        feel_rows = db.read_wellness(conn, day - datetime.timedelta(days=FEEL_WINDOW_DAYS), day)
        loads = db.read_run_loads(conn, _utc_text(runs_from), _utc_text(runs_until))
    finally:
        conn.close()

    # AC-4: one figure per local day; AC-13: with no figure for the day, the newest day held.
    by_day, watches = _readiness_rhr_days(rhr_rows)
    resting_hr = _readiness_signals.resting_hr_signal(by_day, day)
    if resting_hr.state == "no_reading":
        resting_hr = replace(resting_hr, day=max(by_day, default=None))
    feel = _readiness_signals.feel_signal(feel_rows, day)
    # AC-3: a load of null or under 60 is never hard; the signal reads only runs ended by ``at``.
    recovery: RecoverySignal = _readiness_signals.recovery_signal(loads, at)

    fused = _readiness.fuse(day, hrv, resting_hr, feel, recovery, workout)
    return ReadinessResponse(
        day=fused.day,
        timezone=zone.key,
        verdict=fused.verdict,
        fired=list(fused.fired),
        hrv=ReadinessHrv(verdict=hrv.verdict, cause=hrv.cause, day=hrv.day),
        resting_hr=ReadinessRestingHr(
            state=resting_hr.state,
            bpm=resting_hr.bpm,
            mean_bpm=resting_hr.mean_bpm,
            threshold_bpm=resting_hr.threshold_bpm,
            day=resting_hr.day,
            watch=watches.get(day) if day in by_day else None,
        ),
        recovery=ReadinessRecovery(
            state=recovery.state,
            session_end=_local_iso(recovery.session_end, zone),
            load=recovery.load,
            hours=recovery.hours,
            recovered_at=_local_iso(recovery.recovered_at, zone),
        ),
        feel=ReadinessFeel(
            counted=feel.counted,
            days_collected=feel.days_collected,
            worse_items=list(feel.worse_items),
            day=feel.day,
        ),
        workout=fused.workout,
    )
