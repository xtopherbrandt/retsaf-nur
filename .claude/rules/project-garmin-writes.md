---
paths: ["runcoach-cli/src/**", "runcoach-cli/tests/**"]
---
# Writes to the athlete's Garmin account

runcoach writes to a third-party account the athlete owns. A write there cannot be reviewed before
it reaches the watch, and an unattended one runs from Task Scheduler with nobody reading its output.
Codified 2026-12-17 at `/ship-discuss E006` part 2 (F045, F046), from the athlete's rulings Q1-Q8.

## The rule

1. **runcoach changes or deletes only what it created.** A Garmin item is runcoach's when its id is
   in the CLI send record and its name starts `runcoach`. Never a Garmin Coach workout, never the
   athlete's own, never an item matched by date or name alone.
2. **Creating, scheduling and deleting are attended only.** The workout is shown first and written
   only after the athlete's `y`, or on an explicit `runcoach workout remove`.
3. **The unattended path only replaces pace targets in place.** `runcoach sync` may update the pace
   targets of a recorded, upcoming, unedited runcoach workout (`update_workout`: same id, date and
   steps), reads it back and prints what changed. It never creates, moves or deletes anything, and
   never overwrites a workout edited in Connect.
4. **No write is retried within a run, and every write is read back.** After an upload error (other
   than a refusal: login needed, rate limited, not found, or a 4xx status) runcoach looks for what
   landed (exact name, id not in the record, created after the send began); it never re-posts
   blindly. A read-back that differs is undone: an upload deleted, an update put back once.
5. **Units at the vendor edge.** Garmin's pace.zone target is in m/s and `targetValueOne` is the
   slower end. The project speaks s/km with fast and slow ends. Tests pin each end separately.
6. **A workout date is the athlete's local day** in `athlete_timezone`, read from the API, never the
   UTC day or the computer's clock.
7. **An attended in-place change of a workout's length is allowed on a `y`.** `runcoach ready` may
   shorten today's recorded, unedited runcoach workout (work time or repeat count) after showing the
   softened version and reading the athlete's `y` (`update_workout`: same id and date), reads it back
   under rule 4, and records it as softened so the unattended re-send leaves it alone. Added
   2026-12-18 at `/ship-sprint` sprint-036 (F047), from the athlete's ruling R3.
