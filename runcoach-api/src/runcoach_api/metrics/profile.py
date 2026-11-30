"""The altitude smoothing window and its centred mean, shared by the session gate and a course profile.

``ALTITUDE_SMOOTHING_WINDOW`` is the session gate's window (spec/02 section
2.4.4: altitude is smoothed before grade is taken). The spec fixes no size;
3 samples is the explicit, tunable implementation default recorded in F003's
Decision Log (2026-09-03, "S1 altitude smoothing window"), not a citable
formula constant. It lives here, in metrics, so ``ingestion/quality_gates.py``
can import it while metrics imports nothing from ingestion.

``centred_mean`` is the gate's moving average over a plain list: each present
value becomes the mean of the present values within ``window // 2`` places on
either side, one-sided where the list ends. An absent (``None``) value stays
absent and does not contribute to its neighbours.
"""

from __future__ import annotations

from collections.abc import Sequence

ALTITUDE_SMOOTHING_WINDOW = 3


def centred_mean(values: Sequence[float | None], window: int) -> list[float | None]:
    """The centred moving mean of ``values`` over ``window`` places, one-sided at the ends.

    ``window`` must be a positive odd integer. ``None`` entries stay ``None``
    and are skipped as neighbours, so a value whose neighbours are all absent
    is returned unchanged.
    """
    if window < 1 or window % 2 == 0:
        raise ValueError(f"window must be a positive odd integer, got {window!r}")
    half = window // 2
    n = len(values)
    out: list[float | None] = []
    for i, value in enumerate(values):
        if value is None:
            out.append(None)
            continue
        lo = max(0, i - half)
        hi = min(n, i + half + 1)
        window_values = [v for v in values[lo:hi] if v is not None]
        out.append(sum(window_values) / len(window_values))
    return out
