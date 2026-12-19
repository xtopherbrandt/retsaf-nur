#!/usr/bin/env python3
"""Three-way sync check: ancestor openapi.yaml, the UI's file, and the merged openapi.yaml.

Classifies every operation (path + method) and every components.schemas entry by comparing the
ancestor (`git show <base>:contracts/openapi.yaml`), pre-merge HEAD (`git show <head-ref>:...`)
and the UI file, with description/summary/example(s) and x-* keys stripped (S005 dossier
section 2): same, ui-new, ui-only-edited, ours-only-changed, ours-only, both-changed.

Then checks the merged file (--ours):
  * ui-new and ui-only-edited items equal the UI's (ui-new operations carry x-readiness: planned);
  * both-changed items keep HEAD's properties, required list, responses and description, with
    UI-only properties allowed only as optional additions;
  * every other item HEAD has (same, ours-only-changed, ours-only) equals HEAD's as parsed YAML.

Exit 0 with the OK line, 1 naming every miss, 2 when a ref or file cannot be read.

Usage: python contracts/ui_sync_check.py --base 3ce5436 --ui <ui file> [--ours contracts/openapi.yaml]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import yaml

METHODS = ("get", "post", "put", "patch", "delete")
CONTRACT = "contracts/openapi.yaml"


class Unreadable(Exception):
    pass


def _git_yaml(ref: str) -> dict:
    r = subprocess.run(["git", "show", f"{ref}:{CONTRACT}"], capture_output=True, text=True)
    if r.returncode != 0:
        raise Unreadable(f"cannot read {CONTRACT} at ref {ref!r}: {r.stderr.strip()}")
    return yaml.safe_load(r.stdout) or {}


def _file_yaml(path: str) -> dict:
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise Unreadable(f"cannot read file {path!r}: {e}") from e


def _strip(o):
    if isinstance(o, dict):
        return {k: _strip(v) for k, v in o.items()
                if k not in ("description", "summary", "example", "examples") and not k.startswith("x-")}
    if isinstance(o, list):
        return [_strip(x) for x in o]
    return o


def _ops(d: dict) -> dict:
    return {f"{m.upper()} {p}": it[m] for p, it in (d.get("paths") or {}).items()
            for m in METHODS if isinstance(it, dict) and m in it}


def _schemas(d: dict) -> dict:
    return dict((d.get("components") or {}).get("schemas") or {})


def classify(base, head, ui) -> str:
    if base is None and head is None:
        return "ui-new"
    if base is None and ui is None:
        return "ours-only"
    sb, sh, su = (_strip(x) if x is not None else None for x in (base, head, ui))
    if sh == su:
        return "same"
    if sh == sb:
        return "ui-only-edited"
    if su == sb:
        return "ours-only-changed"
    return "both-changed"


def _check_both(name, merged, head, ui, is_op) -> list[str]:
    if merged is None:
        return [f"{name}: both-changed item missing from the merged file"]
    miss = []
    keys = ("responses", "description") if is_op else ("required", "description")
    for k in keys:
        if merged.get(k) != head.get(k):
            miss.append(f"{name}: {k} differs from HEAD's")
    if not is_op:
        mp, hp, up = (x.get("properties") or {} for x in (merged, head, ui))
        for f, v in hp.items():
            if mp.get(f) != v:
                miss.append(f"{name}: property {f} differs from HEAD's")
        for f in mp:
            if f not in hp:
                if f not in up or mp[f] != up[f]:
                    miss.append(f"{name}: property {f} is neither HEAD's nor the UI's")
                elif f in (merged.get("required") or []):
                    miss.append(f"{name}: UI-only property {f} made required")
    return miss


def run(base_ref: str, head_ref: str, ui_path: str, ours_path: str) -> tuple[int, list[str]]:
    base, head, ui, ours = _git_yaml(base_ref), _git_yaml(head_ref), _file_yaml(ui_path), _file_yaml(ours_path)
    counts = {c: [0, 0] for c in ("ui-new", "ui-only-edited", "both-changed")}
    miss: list[str] = []
    for idx, getter in enumerate((_ops, _schemas)):
        is_op = idx == 0
        B, H, U, M = (getter(x) for x in (base, head, ui, ours))
        for name in sorted(set(B) | set(H) | set(U)):
            b, h, u, m = B.get(name), H.get(name), U.get(name), M.get(name)
            label = name if is_op else f"schema {name}"
            if u is None and h is None:
                continue  # removed in both: nothing to keep
            c = "ours-only" if u is None else ("ui-new" if h is None else classify(b, h, u))
            if c in counts:
                counts[c][idx] += 1
            if c == "ui-new":
                if m is None:
                    miss.append(f"{label}: UI-new item missing from the merged file")
                elif is_op:
                    if m.get("x-readiness") != "planned":
                        miss.append(f"{label}: UI-new operation not x-readiness: planned")
                    strip_r = lambda x: {k: v for k, v in x.items() if k != "x-readiness"}  # noqa: E731
                    if strip_r(m) != strip_r(u):
                        miss.append(f"{label}: differs from the UI's")
                elif m != u:
                    miss.append(f"{label}: differs from the UI's")
            elif c == "ui-only-edited":
                if m != u:
                    miss.append(f"{label}: UI edit not taken")
            elif c == "both-changed":
                miss.extend(_check_both(label, m, h, u, is_op))
            elif m != h:
                miss.append(f"{label}: served shape ({c}) differs from HEAD's")
    a, t, k = counts["ui-new"], counts["ui-only-edited"], counts["both-changed"]
    summary = (f"{a[0]} ops / {a[1]} schemas added, {t[0]} ops / {t[1]} schemas taken, "
               f"{k[0]} ops / {k[1]} schemas kept as served")
    if miss:
        return 1, [f"MISS {x}" for x in miss] + [f"ui-04 sync FAILED: {summary}, {len(miss)} missing"]
    return 0, [f"ui-04 sync OK: {summary}, 0 missing"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", required=True)
    ap.add_argument("--ui", required=True)
    ap.add_argument("--ours", default=CONTRACT)
    ap.add_argument("--head-ref", default="HEAD")
    a = ap.parse_args(argv)
    try:
        code, lines = run(a.base, a.head_ref, a.ui, a.ours)
    except Unreadable as e:
        print(f"ui-04 sync ERROR: {e}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return code


if __name__ == "__main__":  # AC-9
    sys.exit(main())
