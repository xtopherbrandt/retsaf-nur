"""The qualified threshold workouts as ``GET /state``'s threshold estimate reads them.

Since F043 a qualified workout is in neither ``efforts`` nor ``excluded``: the estimator lists it
in ``ThresholdPace.confirmations``. The route tests that drove a workout through the real store
read it here: the store's threshold rows, read by the same reader the route calls
(``db.read_threshold_effort_rows`` with the configured ``threshold_workout_names``), replayed by
``threshold_pace.estimate`` at the test's frozen clock with ``riegel_b.POPULATION_B``. Each
workout is its ``Confirmation`` as a dict beside the reader's row fields the old served effort
carried: ``kind``, ``duration_s`` (the counted time ``A``), ``active_blocks``, ``gap_coverage``,
``gps_degraded_fraction`` and ``admitted_by`` (a list, as JSON serves it).
"""

from __future__ import annotations

import dataclasses
from datetime import datetime

from runcoach_api import db as db_module
from runcoach_api.metrics import riegel_b, threshold_pace


def read(as_of: datetime, b: float = riegel_b.POPULATION_B) -> list[dict]:
    """Every qualified workout at or before ``as_of``, oldest first."""
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
        names = db_module._load_config_cached().threshold_workout_names
        rows, _unreadable = db_module.read_threshold_effort_rows(conn, names)
    finally:
        conn.close()
    by_id = {str(row["session_id"]): row for row in rows}
    result = threshold_pace.estimate(rows, as_of, b)
    workouts = []
    for confirmation in result.confirmations:
        row = by_id[confirmation.session_id]
        admitted_by = row.get("admitted_by")
        workouts.append(
            {
                **dataclasses.asdict(confirmation),
                "kind": row["kind"],
                "duration_s": threshold_pace.active_time_of(row),
                "active_blocks": row.get("active_blocks"),
                "gap_coverage": row.get("gap_coverage"),
                "gps_degraded_fraction": row.get("gps_degraded_fraction"),
                "admitted_by": None if admitted_by is None else list(admitted_by),
            }
        )
    return workouts
