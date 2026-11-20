"""A run's steady-stretch response summary (F037, reference sections 2 to 5).

**Pure, by design**, on the pattern of ``metrics/gap_stretches.py``: it reads the list
``session_features.segment_rows`` returns (counted segments only, in time order) and imports neither
the store nor the configuration nor the web layer. Each segment is read by key; its numbers go
through ``metrics.finite``.

- ``minute_blocks`` cuts the stream into one-minute blocks (reference section 3).
- ``steady_flags`` marks the steady minutes (section 4, ruling R2).
- ``summarize`` decides the run's status (section 2) and builds the JSON-ready body the store saves
  and the week reads: the steady and band minute counts, each steady minute, each band minute, and
  decoupling on band minutes (section 5, rulings R3 and R4), and, for a computed run, the long-run
  fade keys ``metrics.long_run_fade.run_fade`` builds from the same blocks and flags and the
  session's ``timer_time_s`` and ``duration_s`` (F040 reference section 2).

The body's ``steady`` lists every steady minute of a computed run in time order, each as
``minute``, ``gap_pace_s_km``, ``hr`` and ``ef``, unrounded (F038 reference section 1); ``band`` is
its in-band subset, entry for entry and in the same order, so ``steady_minutes`` is ``len(steady)``
and ``band_minutes`` is ``len(band)``. Both lists are empty for any other status.

A segment is **degenerate**, and is handled like a segment with no HR (the open block is dropped,
the segment joins no block, the chain ends), when any of ``t_start``, ``dt``, ``v_actual``, ``g``
or ``heart_rate`` is absent or not a finite number, when ``dt`` or ``heart_rate`` is not positive,
when ``moving_gap`` or ``hr_excluded`` is true, or when it is graded and its ``i`` is not finite
(so a block's ``max_grade`` is never nan).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from runcoach_api.metrics import long_run_fade
from runcoach_api.metrics.finite import finite

# The rules. Changing any of these constants, or the segment stream, grade or GAP code this module
# reads (``session_features.segment_rows``, ``metrics.grade``, ``metrics.gap``), raises
# RULES_VERSION, so saved rows computed under the older rules show as such.
#: A block closes when its summed ``dt`` reaches this many seconds (reference section 3).
BLOCK_S = 60.0
#: A steady minute starts at least this many minutes into the run (R2).
MIN_MINUTE = 10.0
#: The largest share of a steady minute's time on ungraded segments (R2).
UNGRADED_MAX = 0.20
#: The steepest ``abs(i)`` a steady minute may hold (R2).
GRADE_MAX = 0.03
#: Each neighbour's GAP pace is within this fraction of the minute's own (R2).
PACE_TOL = 0.05
#: The band, in GAP s/km: from inclusive, to exclusive (4:45-5:15/km, R3).
BAND_FROM_S_KM = 285.0
BAND_TO_S_KM = 315.0
#: The threshold-tied band, as fractions of threshold speed: a steady minute of a run with
#: threshold pace ``T`` is tied when ``T / TIED_TO_FRACTION <= pace < T / TIED_FROM_FRACTION``
#: (80-88 % of threshold speed, F038 reference section 3, ruling R2).
TIED_FROM_FRACTION = 0.80
TIED_TO_FRACTION = 0.88
#: Decoupling needs at least this many band minutes (R4).
DECOUPLING_MIN_BAND_MINUTES = 20
#: The version of the rules a saved body was computed under. It covers the constants above, the
#: ``steady`` list of every steady minute (F038 reference section 1) and the long-run fade keys
#: ``metrics.long_run_fade.run_fade`` builds (F040 reference section 2), with that module's
#: constants: version 2 is the first whose computed bodies carry both.
RULES_VERSION = 2

STATUS_NOT_1HZ = "not_1hz"
STATUS_NOT_CHEST_STRAP = "not_chest_strap"
STATUS_NO_SEGMENTS = "no_segments"
STATUS_COMPUTED = "computed"
TOO_FEW_BAND_MINUTES = "too_few_band_minutes"


@dataclass(frozen=True)
class Block:
    """One one-minute block (reference section 3), unrounded.

    ``minute`` is its first segment's ``t_start`` less the stream's first, in minutes; ``t`` its
    summed ``dt``; ``max_grade`` is None when no segment in it is graded; ``chain`` changes
    whenever a dropped segment or block lies between two blocks.
    """

    minute: float
    t: float
    gap_pace_s_km: float
    hr: float
    max_grade: float | None
    ungraded_share: float
    ef: float
    chain: int


def _degenerate(seg: Mapping[str, object]) -> bool:
    t_start = finite(seg.get("t_start"))
    dt = finite(seg.get("dt"))
    v = finite(seg.get("v_actual"))
    g = finite(seg.get("g"))
    hr = finite(seg.get("heart_rate"))
    if t_start is None or dt is None or v is None or g is None or hr is None:
        return True
    if dt <= 0.0 or hr <= 0.0:
        return True
    if seg.get("moving_gap") or seg.get("hr_excluded"):
        return True
    return bool(seg.get("graded")) and finite(seg.get("i")) is None


def _make_block(open_segs: list[Mapping[str, object]], t0: float, chain: int) -> Block | None:
    dts = [float(s["dt"]) for s in open_segs]
    t = math.fsum(dts)
    dist = math.fsum(float(s["v_actual"]) * float(s["g"]) * d for s, d in zip(open_segs, dts))
    if not (math.isfinite(dist) and dist > 0.0):
        return None
    pace = 1000.0 * t / dist
    hr = math.fsum(float(s["heart_rate"]) * d for s, d in zip(open_segs, dts)) / t
    graded = [abs(float(s["i"])) for s in open_segs if s.get("graded")]
    ungraded_t = math.fsum(d for s, d in zip(open_segs, dts) if not s.get("graded"))
    return Block(
        minute=(float(open_segs[0]["t_start"]) - t0) / 60.0,
        t=t,
        gap_pace_s_km=pace,
        hr=hr,
        max_grade=max(graded) if graded else None,
        ungraded_share=ungraded_t / t,
        ef=(60000.0 / pace) / hr,
        chain=chain,
    )


def minute_blocks(segments: Sequence[Mapping[str, object]]) -> list[Block]:
    """The run's one-minute blocks, in time order (reference section 3 and module docstring).

    A segment that starts later than the previous counted segment ended opens a new block: when a
    block was open, it is dropped and the chain ends; when the previous block had just closed,
    nothing is dropped and the chain continues (the planning ruling of 2026-11-18).
    """
    blocks: list[Block] = []
    if not segments:
        return blocks
    t0 = finite(segments[0].get("t_start"))
    open_segs: list[Mapping[str, object]] = []
    open_t = 0.0
    prev_end: float | None = None
    chain = 0
    broken = False

    for seg in segments:
        if t0 is None:
            t0 = finite(seg.get("t_start"))
        if _degenerate(seg):
            open_segs, open_t = [], 0.0
            broken = True
            prev_end = None
            continue
        t_start = float(seg["t_start"])
        dt = float(seg["dt"])
        if prev_end is not None and t_start > prev_end and open_segs:
            open_segs, open_t = [], 0.0
            broken = True
        open_segs.append(seg)
        open_t += dt
        prev_end = t_start + dt
        if open_t >= BLOCK_S:
            if broken and blocks:
                chain += 1
            broken = False
            made = _make_block(open_segs, t0 if t0 is not None else t_start, chain)
            if made is None:
                broken = True
            else:
                blocks.append(made)
            open_segs, open_t = [], 0.0
    return blocks


def _within(neighbour: Block, own: Block) -> bool:
    return abs(neighbour.gap_pace_s_km - own.gap_pace_s_km) / own.gap_pace_s_km <= PACE_TOL


def steady_flags(blocks: Sequence[Block]) -> list[bool]:
    """For each block, whether it is a steady minute (reference section 4)."""
    out: list[bool] = []
    for k, b in enumerate(blocks):
        prev_b = blocks[k - 1] if k > 0 else None
        next_b = blocks[k + 1] if k + 1 < len(blocks) else None
        out.append(
            b.minute >= MIN_MINUTE
            and b.ungraded_share <= UNGRADED_MAX
            and b.max_grade is not None
            and b.max_grade <= GRADE_MAX
            and prev_b is not None
            and prev_b.chain == b.chain
            and next_b is not None
            and next_b.chain == b.chain
            and _within(prev_b, b)
            and _within(next_b, b)
        )
    return out


def in_band(pace_s_km: float) -> bool:
    """Whether a GAP pace lies in the band, from inclusive, to exclusive (R3)."""
    return BAND_FROM_S_KM <= pace_s_km < BAND_TO_S_KM


def in_tied_band(pace_s_km: float, threshold_s_km: float) -> bool:
    """Whether a GAP pace lies in the band tied to threshold pace ``threshold_s_km`` (F038
    reference section 3): from ``T / 0.88`` inclusive to ``T / 0.80`` exclusive, each edge the
    threshold divided by its fraction, in floats and unrounded (multiplying by a reciprocal gives
    other edges for many ``T``)."""
    return threshold_s_km / TIED_TO_FRACTION <= pace_s_km < threshold_s_km / TIED_FROM_FRACTION


def _body(status: str) -> dict:
    """The body with every key a saved row carries; ``steady`` and ``band`` stay empty unless
    ``summarize`` computes the run (``steady`` every steady minute, ``band`` its in-band subset)."""
    return {
        "rules_version": RULES_VERSION,
        "status": status,
        "steady_minutes": None,
        "band_minutes": None,
        "steady": [],
        "band": [],
        "decoupling_pct": None,
        "decoupling_unavailable": None,
    }


def summarize(
    session: Mapping[str, object],
    load_segments: Callable[[], Sequence[Mapping[str, object]]],
) -> dict | None:
    """The run's summary body, or None for a session whose ``sport`` is not ``running``.

    ``not_1hz`` and ``not_chest_strap`` are decided from ``session`` before ``load_segments`` is
    called (reference section 2); then ``no_segments`` when it returns none, else ``computed``.
    """
    if session.get("sport") != "running":
        return None
    if session.get("recording_interval") != "1hz":
        return _body(STATUS_NOT_1HZ)
    if session.get("hr_source") != "chest_strap":
        return _body(STATUS_NOT_CHEST_STRAP)
    segments = load_segments()
    if not segments:
        return _body(STATUS_NO_SEGMENTS)

    blocks = minute_blocks(segments)
    flags = steady_flags(blocks)
    steady = [b for b, f in zip(blocks, flags) if f]
    band = [b for b in steady if in_band(b.gap_pace_s_km)]
    body = _body(STATUS_COMPUTED)
    body["steady"] = [
        {"minute": b.minute, "gap_pace_s_km": b.gap_pace_s_km, "hr": b.hr, "ef": b.ef} for b in steady
    ]
    # The band entries are the steady entries whose pace is in band: one list, filtered.
    body["band"] = [dict(m) for m in body["steady"] if in_band(m["gap_pace_s_km"])]
    body["steady_minutes"] = len(body["steady"])
    body["band_minutes"] = len(body["band"])
    if len(band) >= DECOUPLING_MIN_BAND_MINUTES:
        half = len(band) // 2
        first = math.fsum(b.ef for b in band[:half]) / half
        second = math.fsum(b.ef for b in band[half:]) / (len(band) - half)
        body["decoupling_pct"] = (first - second) / first * 100.0
    else:
        body["decoupling_unavailable"] = TOO_FEW_BAND_MINUTES
    # The long-run fade (F040 reference section 2), on the same blocks and flags: ``fade``,
    # ``fade_unavailable`` and ``fade_minutes``. Only a computed body carries these keys.
    body.update(
        long_run_fade.run_fade(blocks, flags, session.get("timer_time_s"), session.get("duration_s"))
    )
    return body
