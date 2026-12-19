# Contracts

Machine-readable interface contracts for the Run Coaching System. This is the
`specification/` folder's operational sibling: `specification/` holds the human
design spec; `contracts/` holds the API contract the code is built and checked
against.

## `openapi.yaml` — the UI↔engine API contract

`openapi.yaml` is the **target contract** for the athlete-facing UI (web +
mobile) talking to the coaching engine. It is authored top-down from the engine
spec (`specification/spec/01`–`09`) — the engine owns the domain objects; this
file is their serialization over HTTP. It is **OpenAPI 3.1** and is the source
of truth both sides build from: the backend converges its handlers to it, and
the UI generates its client from it.

### Target vs. as-built

- **Target** = this file. What the API *should* expose, including endpoints not
  built yet.
- **As-built** = what `runcoach-api` actually serves, emitted for free by
  FastAPI at **`/openapi.json`** (and browsable at `/docs`).

The two are reconciled deliberately, not assumed equal. The diff between this
file's `implemented` endpoints and `/openapi.json` should be empty; the diff on
everything else is the build backlog.

### Custom extensions

Every operation carries three vendor extensions:

| Extension | Meaning |
|---|---|
| `x-readiness` | `implemented` \| `stubbed` \| `planned` — the endpoint's state in the backend today. |
| `x-owner-spec` | The engine spec section (or feature) that **owns** the underlying object; go there for field-level truth. |
| `x-story` | The UI user story/stories the operation serves. |

The UI project's contract passes add three more, on operations, schemas or single
properties:

| Extension | Meaning |
|---|---|
| `x-addition` | Which UI-section contract addition introduced the item (for example `ui-06 §6.13 #11`). |
| `x-invariant` | A rule the schema alone cannot express. |
| `x-provisional` | A value list the engine owners have not fixed yet. |

### Last UI contract pass

The UI project edits its own copy of this file and returns it. Each return is
merged three-way, with the commit the copy was taken from as the common ancestor,
so that backend changes made since are not read as UI edits. The last pass merged
the UI's `ui-04-openapi.yaml` ("contract pass 2026-12-18"), copied from this file
at commit `3ce5436` (2026-09-08, `0.1.0-draft`), into `0.8.0-draft` (S005,
2026-12-19):

- operations and schemas new in the UI copy were added as `planned`, their
  `x-addition`, `x-story` and `x-owner-spec` kept;
- planned operations and schemas only the UI copy changed were taken as the UI
  wrote them;
- on the operations and schemas both sides changed, the shape the engine serves
  was kept exactly as before the merge. The UI copy's extra properties on served
  schemas were not added, because a served component stays exact to
  `/openapi.json`; they are recorded with their ui-04 text as backlog (IDEA-314),
  to be added in the change that makes the engine serve each one. Two planned
  operations, `POST /connections/garmin` and `POST /sync/plan`, were also kept as
  they were, because this file had edited their notes and descriptions since the
  copy was taken and the UI copy had edited them too.

`contracts/ui_sync_check.py --base 3ce5436 --ui <the UI copy>` re-derives those
classes and checks the merge. The next pass takes this merge's commit as its
ancestor, once the merged file is handed back to the UI project as its new base.

`implemented` today: `GET /health`, `/sessions` (`POST`, `GET /{id}`,
`DELETE /{id}`), `GET /metrics/hrv` (F005, 2026-09-09),
`GET /sessions/{id}/features` (F013, 2026-10-04: grade-adjusted pace, NGP and the
session descriptors, computed on read, nothing stored) and `GET /me` and
`PATCH /me` (F016, 2026-10-07: each profile field with its source and the HR
anchors; entered profile values, display_name and units). Everything else is
`planned` and is served by a mock until the backend catches up.

## How to use it

- **Client generation (UI):** generate types/client from `openapi.yaml` so the
  UI codes to the contract, never to whatever the backend happens to serve today.
- **Mock server:** run a mock from `openapi.yaml` to develop against `planned`
  endpoints before they exist.
- **Conformance / drift check (recommended CI):** `check_drift.py` generates the
  as-built schema in-process and asserts that every path marked
  `x-readiness: implemented` here still matches its as-built shape (operation
  exists, keeps its method + success status, same required request fields). Any
  drift fails the check rather than rotting silently; non-`implemented` paths are
  exempt (not built yet), and response-typing gaps are printed as advisory notes,
  not failures. Run it:

  ```sh
  uv run --package runcoach-api --with pyyaml python contracts/check_drift.py
  ```

  Installed as `.github/workflows/contract-drift.yml`, which runs it on pushes
  to `main` and on pull requests touching `contracts/**`, `runcoach-api/**` or
  the workflow itself. T131 **moved** the workflow there from
  `contracts/contract-drift.yml` and left no copy behind: the duplicate at that
  path is what let this sentence assert a wiring that did not exist for months
  (IDEA-067). It also still runs from the acceptance probe of any task that
  changes a live route, which is the only thing that ran it before.
  A green check is a narrower signal than the name suggests — the list above is
  the whole of what is compared.

## Editing rules

- **Keep `implemented` endpoints exact to `/openapi.json`.** When the backend
  changes a live endpoint, fold the change into this file in the same change set
  so the two never disagree.
- **Additive and versioned.** Prefer additive changes; bump `info.version` on a
  breaking one. The UI targets the contract, so a silent breaking edit breaks the
  UI. The two version fields differ on purpose: the served `/openapi.json`
  `info.version` is the engine's own (`main.py` passes no `version` to
  `FastAPI`, so it serves FastAPI's default, which is not read from
  `runcoach_api.__version__` and only equals it while both are `0.1.0`), the
  contract's `info.version` is the target contract's, and `check_drift.py`
  compares neither. Serving the contract's version would claim the backend
  implements the whole target contract.
- **Reconcile before committing a refresh.** Diff the built surface against this
  file first; so far every backend change has been additive (no contradictions).
- **Don't hand-edit generated output.** This file is authored, not generated;
  `/openapi.json` is generated, not authored. Keep that direction.

## Open backend alignments (tracked in the contract's header comment)

1. Type `GET /sessions/{id}` with a Pydantic `SessionDetail` response model so it
   contributes a precise schema to `/openapi.json` (today it returns an untyped
   dict).
2. Auth + athlete scoping in the contract from day one (backend is
   single-athlete/no-auth; `athlete_id` is already modelled).
3. Uniform error envelope + `?since=` cursor pagination (as-built still returns
   FastAPI-default `{detail}` / plain text).
4. Resource naming: `sessions` (ingested activity records) vs. `workouts`
   (engine-planned prescriptions) — this file uses both deliberately.

## Related

- Human design spec: `../specification/`
- UI specification (authoring home of this contract): the "Run Coaching System
  Specification" project — `spec/ui-00-outline.md` §4 and
  `spec/ui-development-plan.md` (contract-convergence approach + backend
  recommendations).
