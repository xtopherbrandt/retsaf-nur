"""F044 AC-12: the two pace rules are research/00 rows with stable IDs, and ``metrics/paces.py``
cites both.

REG-36 is the band-width rule (AC-2: a range widened in speed by 2, 3 or 5 % by the anchor's label,
zone 1 ending at 84 % of threshold speed); REG-37 is the VO2max and speed anchor rule (AC-4, AC-5:
the race line from 3 to 5 km for VO2max, the mile race line or faster for speed and strides). Each
is read from ``specification/research/00-design-decisions.md`` by its ``**REG-N.**`` heading, and the
module's source is searched for each ID.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DECISIONS = REPO / "specification" / "research" / "00-design-decisions.md"
PACES = REPO / "runcoach-api" / "src" / "runcoach_api" / "metrics" / "paces.py"
RULES = {
    "REG-36": ("84 %", "2 %", "3 %", "5 %", "pace / (1 + p)", "pace / (1 - p)"),
    "REG-37": ("VO2max", "3 to 5 km", "mile race line", "speed reps and strides"),
}


def _rule(text: str, rule_id: str) -> str:
    """The rule sentence under ``**<rule_id>.**``, whitespace flattened."""
    found = re.findall(rf"^\*\*{re.escape(rule_id)}\.\*\* (.+)$", text, flags=re.MULTILINE)
    assert len(found) == 1, f"{rule_id}: {len(found)} headings in {DECISIONS.name}"
    return " ".join(found[0].split())


def test_ac12_rules_cited() -> None:
    # AC-12: each rule has a stable ID in research/00 and metrics/paces.py cites both.
    text = DECISIONS.read_text(encoding="utf-8")
    ids = [int(n) for n in re.findall(r"^\*\*REG-(\d+)\.\*\*", text, flags=re.MULTILINE)]
    assert 36 in ids and 37 in ids and ids.index(37) == ids.index(36) + 1, ids
    for rule_id, phrases in RULES.items():
        rule = _rule(text, rule_id)
        print(f"{rule_id}: {rule}")
        for phrase in phrases:
            assert phrase in rule, f"{rule_id} lacks {phrase!r}"
    source = PACES.read_text(encoding="utf-8")
    cited = {rule_id: rule_id in source for rule_id in RULES}
    print(f"{PACES.name} cites {cited}")
    assert all(cited.values()), f"{PACES.name} does not cite {[r for r, c in cited.items() if not c]}"
