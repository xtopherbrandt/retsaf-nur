"""The qualified threshold workouts as ``GET /state`` serves them.

Since F043 a qualified workout is in neither ``efforts`` nor ``excluded``: the route serves it in
the ``functional_threshold_pace`` determinant's ``confirmations`` (and, when it started in the last
``workout_check_days``, in ``workout_check``). The route tests read it here from the served body:
each workout is its served ``confirmations`` entry (``session_id``, ``start_time`` as served,
``workout_name``, ``gap_pace_s_per_km``, ``confirmed``, ``off_by``, ``label_before``) with its
served ``workout_check`` entry under ``check`` (``None`` when it is not listed there).

The route serves no admission or window field for a workout, so beside the served entry each
carries the store reader's row fields the old served effort carried, read by the reader the route
calls (``db.read_threshold_effort_rows`` with the configured ``threshold_workout_names``): ``kind``,
``duration_s`` (the counted time ``A``), ``active_blocks``, ``gap_coverage``,
``gps_degraded_fraction`` and ``admitted_by`` (a list, as JSON would serve it). Nothing here
re-runs the estimator: a confirmation the route drops, adds or changes is what the tests see.
"""

from __future__ import annotations

from runcoach_api import db as db_module
from runcoach_api.metrics import threshold_pace


def read(served: dict) -> list[dict]:
    """Every qualified workout a served ``functional_threshold_pace`` determinant lists in
    ``confirmations``, in the served (oldest first) order."""
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
        names = db_module._load_config_cached().threshold_workout_names
        rows, _unreadable = db_module.read_threshold_effort_rows(conn, names)
    finally:
        conn.close()
    by_id = {str(row["session_id"]): row for row in rows}
    checks = {check["session_id"]: check for check in served["workout_check"]}
    assert set(checks) <= {c["session_id"] for c in served["confirmations"]}, (checks, served["confirmations"])
    workouts = []
    for confirmation in served["confirmations"]:
        row = by_id[confirmation["session_id"]]
        admitted_by = row.get("admitted_by")
        workouts.append(
            {
                **confirmation,
                "check": checks.get(confirmation["session_id"]),
                "kind": row["kind"],
                "duration_s": threshold_pace.active_time_of(row),
                "active_blocks": row.get("active_blocks"),
                "gap_coverage": row.get("gap_coverage"),
                "gps_degraded_fraction": row.get("gps_degraded_fraction"),
                "admitted_by": None if admitted_by is None else list(admitted_by),
            }
        )
    return workouts
