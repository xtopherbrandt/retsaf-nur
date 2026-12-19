# Changelog

## Unreleased

## 2026-12-19 — Sprint 037: The UI's planned endpoints folded into the API contract

S005: `contracts/openapi.yaml` now carries ui-04's 31 new operations and 27 schemas.

- ui-04's edits to 7 planned operations and 15 schemas taken.
- 7 built operations and 9 schemas kept exactly as served: no served behaviour changed
  (`contracts/check_drift.py`: no drift).
- New `contracts/ui_sync_check.py` proves the merge counts three ways (base, served, UI).
- `contracts/ui-04-openapi.yaml` removed; 8 shape contradictions recorded as IDEA-304 to IDEA-311.

## 2026-12-18 — Sprint 036: Morning readiness check, and the send-record fixes

### How ready are you today: `runcoach ready`

F047: `runcoach ready [--day YYYY-MM-DD]` (default: your local today) judges the day GREEN, AMBER or
RED, says why, and when today's workout is one runcoach sent offers a softened copy or its removal.
It exits 0 for every verdict.

**It fetches first.** Before the first question it fetches from Garmin as `runcoach sync` does, so
the verdict reads last night's HRV and this morning's resting HR. A fetch that fails prints `Could
not fetch from Garmin` and why; the check then judges the stored data and dates each signal line,
for example `(as of Wed 16 Dec)`. When the API itself cannot be reached it stops before the first
question with `could not reach API at <url>. Is it running?` and exits 1.

**Five questions, each skippable.** Fatigue, sleep, soreness, stress and mood on a 1-5 scale (1 =
best); Enter skips an item and an answer outside 1-5 asks the same item again. The answers are
stored for your local day; running it again that day asks again and replaces them, except that
skipping all five keeps the earlier answers and prints `kept this morning's answers` (or `no
answers stored for today` when the day has none).

**Four signals, one line each.**

- `HRV:` the overnight HRV verdict (normal, suppressed, or unavailable with its cause).
- `resting HR:` today's Garmin resting HR against the mean of the 28 days before. It reads elevated
  when it is at least max(2 SD, 3 bpm) above that mean today and on one of the two days before, and
  `not enough days` with fewer than 14 of those 28.
- `recent hard sessions:` the last run whose HR load is 60 or more, its load, and whether its
  recovery time has passed: 48 h from its end, 72 h at an HR load of 90 or more. On the athlete's
  runs that is 18 of 65 runs in the last 120 days, 7 of them at 90 or more.
- `how you feel:` counts only once 28 days of the last 42 have an answer; until then it reads `how
  you feel: N of 28 days collected, not counted yet` and plays no part in the verdict. After that,
  each item is compared with your own last 42 days, and an item 1.5 z or more worse than usual
  counts as worse; a day with no answer reads `how you feel: not answered today`.

**The verdict.** RED when the HRV side is degraded (HRV suppressed, or HRV unavailable with resting
HR elevated) and 2 or more feel items are worse. AMBER when not red and HRV is suppressed, resting HR
is elevated, 2 or more feel items are worse, or a hard session's recovery time has not passed and
today's workout is hard; the line names which fired. Otherwise GREEN with `Go as planned`: nothing is
offered or sent, and green never makes a day harder. With HRV unavailable the verdict never reads
GREEN on a day where resting HR is elevated or one feel item is worse. Over the athlete's last 120
days, with no feel answers and no recovery signal, the check gave 99 GREEN, 21 AMBER and 0 RED.

**What it offers, and only on a y.**

- AMBER on a runcoach workout: it prints the softened workout, about 40% less work with paces
  unchanged (tempo work time x0.6 rounded down to the minute, so 20:00 becomes 12:00; VO2max reps
  x0.6 rounded down, at least 2, even below `workout send`'s knob ranges), and asks `Send the
  softened version to Garmin? [y/N]`. On a y it changes Garmin's own copy in place (same workout,
  same day), reads it back, and marks the send record entry softened; a read-back that differs puts
  the workout back.
- RED on a runcoach workout: `Run easy or rest today` and `Remove today's workout from Garmin?
  [y/N]`; a y removes it as `runcoach workout remove` does.
- A Garmin Coach session, or nothing scheduled: advice only (amber: `cut the work by about 40% or
  drop one intensity`; red: `run easy or rest`), never a Garmin write. A Garmin Coach session counts
  as hard unless its name contains Easy, Recovery or Stride.
- Garmin's calendar cannot be read: the verdict and reasons still print, the workout line reads
  `today's workout unknown (Garmin: <reason>)`, and nothing is offered.

Any answer but y writes nothing (`nothing sent`).

**Sync leaves a softened workout alone.** `runcoach sync`'s re-send makes no Garmin call for a
workout softened by `runcoach ready` and prints no changed-in-Connect line for it.

### Fixes

- **A workout renamed in Connect no longer holds its day.** Such a workout is no longer runcoach's:
  `runcoach workout send` now sends on its day (the clash note names it like any other workout
  runcoach did not send), and `runcoach workout remove` on that day prints `No runcoach workout on
  <day>.` without opening Garmin. `runcoach workout list` still shows it.
- **Remove, sync and send change the send record one at a time.** Each now re-reads and writes only
  its own entry under a lock file beside the record (`workouts-sent.json.lock`), so one command no
  longer reverts what another changed meanwhile. A second command waits up to 10 s, then stops with
  a message that the send record is in use by another runcoach command; try again. A lock left by a
  command that died (older than 60 s, or on Linux and macOS its process gone) is taken over, and two
  commands that find the same stale lock never both hold it. `runcoach workout remove` reads the
  record again after your y; when the entry changed while the prompt waited it says so and exits 1
  without a Garmin call. Sync's re-send and `runcoach ready`'s soften read the entry again under the
  lock before writing to Garmin and hold the lock until the record is saved; an entry another command
  changed meanwhile gets no Garmin write (sync prints `... changed by another runcoach command; left
  as it is`, ready `... changed by another runcoach command since it was read; nothing sent`).

## 2026-12-17 through 2026-12-18 — Sprints 034–035: Today's paces, send a workout to the watch, re-send moved paces

### Send a workout to the watch: `runcoach workout send`, `list` and `remove`

F045: `runcoach workout send` puts a tempo or VO2max workout with today's paces on your Garmin
calendar, so the watch guides the session at runcoach's paces. It reaches Garmin through the
unofficial garminconnect route `runcoach sync` already uses, with sync's login (`runcoach sync
login`), its messages and the same risk: it may break when Garmin changes its private endpoints,
and its use is at your own risk under Garmin's terms. `runcoach workout --help` names the route and
`runcoach sync --help` states the risk.

**The two workouts and their knobs.**

- `runcoach workout send tempo --date YYYY-MM-DD [--work M:SS]`: warm-up 15:00 with no target, work
  at the tempo row of `runcoach paces` (20:00 by default, `--work` 20:00 to 40:00), cool-down 15:00
  with no target. With the default it is named `runcoach Tempo 20:00`.
- `runcoach workout send vo2max --date YYYY-MM-DD [--reps N] [--rep M:SS] [--recovery M:SS]`:
  warm-up 10:00, then `--reps` (3 to 8, default 5) repeats of work at the VO2max row (`--rep` 2:00 to
  5:00, default 3:00) and a recovery with no target (`--recovery` 50 % to 100 % of the rep, by default
  two-thirds of it: 2:00 for 3:00), then cool-down 10:00. With the defaults it is named `runcoach VO2max 5x3:00`.
- A knob outside its range, a date before today (your local day), or a day that already holds a
  runcoach workout exits 2 and sends nothing; the last names the workout and says to remove it first
  (one runcoach workout a day). A tempo or VO2max row that is unavailable prints, for example,
  `tempo unavailable: no threshold pace` and exits 1 without opening Garmin. Race pace, speed and
  hill workouts cannot be sent.

**Nothing is written until you answer y.** The command prints the workout's steps with their paces
and the `rests on:` line, then asks `Send to Garmin? [y/N]`; N, Enter or `--dry-run` writes nothing.
After a y it uploads once, reads the workout back and compares every step and each end of each pace
target (within 1 mm/s), schedules it on the day, and records it in `workouts-sent.json` beside the
CLI config, keyed by the Garmin workout id. It ends with `Sent. It is on your Garmin calendar for
Sat 19 Dec; sync your watch to get it.` A read-back that differs deletes the upload, schedules
nothing, names the step that differed and exits 1. When the calendar entry cannot be confirmed after
scheduling, it says so: `runcoach workout remove` will then delete only the workout, and the calendar
entry may need taking off in Connect.

**Errors are never retried.** An upload that fails with a timeout or a server error may still have
reached Garmin, so runcoach looks through your workout list for one with the same name, not in the
send record and created no earlier than the second the send began; it keeps that copy when it reads
back as sent (scheduled and recorded as above), deletes it when it does not, and otherwise says the
workout was not sent. A refusal (login needed, rate limited or another 4xx) creates nothing and is
not looked for. A schedule that fails is checked on the calendar and the upload deleted when it is
not found there, never scheduled twice; a send record that cannot be saved prints both Garmin ids and
exits 1.

**Beside a Garmin Coach workout.** When Garmin's calendar already has a workout runcoach did not send
on that day, it prints `Note: Garmin's calendar already has "Tempo Run" on Sat 19 Dec. Both will be
there; pick one on the watch.` and sends; the other workout is never touched.

**`runcoach workout list`** prints each recorded workout's date and name, and per work step the range
sent beside today's range. **`runcoach workout remove <date>`** asks y/N, then takes runcoach's
workout off that day's calendar and out of your Garmin workout library and drops it from the record;
nothing else on that day receives a call. A day with no recorded runcoach workout says so and exits 1.
A calendar entry already gone counts as removed. A workout renamed in Connect (its name no longer
starts with `runcoach`) is no longer runcoach's: nothing is written, and the command says to remove
it in Connect. A remove that stops between the calendar and the library keeps the entry and exits 1;
running it again finishes.

**`GET /workouts/shapes/{name}`** (`tempo` or `vo2max`, read-only) serves the workout's step tree with
each work step's range copied unrounded from the `GET /paces` row, the `rests on:` line, the knobs,
`today` and `status` (`unavailable` with the row's reason when that row is). A knob out of range or a
`date` before today is a 422 naming it; any other name is a 404. The contract gains
`getWorkoutShape`, implemented; the change is additive and `info.version` stays `0.8.0-draft`. The
API holds no Garmin login and writes nothing; only the CLI talks to Garmin.

### `runcoach sync` re-sends moved paces

F046: after its uploads and tags, `runcoach sync` re-sends each recorded runcoach workout still ahead
whose paces moved. A workout's day is read from Garmin's calendar, so one dragged to another day in
Connect is followed there. For each one it asks the API for today's targets with the knobs it was
sent with and, when any end of any work step differs from what was sent by more than 1 mm/s (exactly
1 mm/s is not moved), replaces the pace targets in place, reads them back and prints
`Re-sent runcoach Tempo 20:00 for Sat 19 Dec: 4:10.7-4:26.2 -> <new range>; sync your watch to get
it`. A band that only widens (tempo going from `medium` to `low`) counts as moved.

What it never does: create, move, schedule, unschedule or delete a workout; touch a workout that is
not in the send record; re-send one dated before today, or one dated today when a run stored today
carries its name; overwrite a workout edited or renamed in Connect (it prints `runcoach Tempo 20:00
(Sat 19 Dec) changed in Connect; not updated` and skips it on every later sync); strip or guess
targets when today's row is unavailable or the API has no shape route (it prints `... left as sent:
<reason>`); or retry a write within one run. A workout deleted in Connect is dropped from the record.
A re-send that fails or reads back wrong is put back once to what was sent, prints `... re-send
failed: <why>`, and makes sync exit 1; the next sync tries again. With no workouts sent, sync makes no
call for this step. `runcoach sync --help` says it re-sends runcoach workouts whose paces moved.

### Today's training paces: `runcoach paces` and `GET /paces`

F044: `runcoach paces` shows today's pace for each kind of workout, worked out on each read from
the current threshold pace (`GET /state`'s `functional_threshold_pace`) and your race line (the
projection over your tagged races), with Garmin Coach's latest target for that kind of workout
beside it. Nothing is stored: a new race or a new threshold moves every pace on the next read.

**What it prints.** First the race the paces rest on, as `rests on: Half 2026-11-29, 1:31:36`: the
most recent race behind the anchors, named by the nearest standard distance within 3 % (1500 m,
Mile, 3K, 5K, 10K, 15K, 10 mile, Half, Marathon), else its distance in km, with its local date and
its time cut to the second (`rests on: no race` without one). Then one row per workout type, in
this order: `recovery`, `easy`, `long_run`, `tempo`, `vo2max_intervals`, `speed`, `hill_repeats`,
`race_pace`. Each row gives its range in min:sec per km to a tenth of a second, its effort (RPE)
where it has one, the anchor's confidence label and the band applied, why the row is unavailable,
and last Garmin Coach's target.

**How each pace is worked out.**

- Zones from threshold pace: zone 1 is slower than 84 % of threshold speed (threshold pace / 0.84,
  5:07.3/km for a 4:18.2/km threshold), zone 2 runs from there to threshold, zone 3 is faster.
  `GET /paces` serves the zones; `runcoach paces` prints the rows only.
- Easy, long and recovery runs: the zone 1 edge and slower, with no band; recovery adds RPE 2-3.
- Tempo: threshold pace widened by its label, ±2 % at `high`, ±3 % at `medium` and ±5 % at `low`,
  applied to speed (the fast end is pace / (1 + p), the slow end pace / (1 - p)).
- VO2max reps: the race line's 3 km pace widened to the fast end and its 5 km pace widened to the
  slow end, by the race line's label, then kept between the mile race line (never faster) and
  tempo's fast end (never slower), so VO2max and tempo do not overlap. Critical speed is not read
  for these reps.
- Speed reps and strides: the mile race line or faster, RPE 9, no slow end.
- Hill repeats: RPE 8-9 only, no pace.
- Race pace: your active goal's target time over its distance; without a target time, the
  projected finish pace; widened by the projection's label (`low` when only the target time is
  there). With no active goal, or a goal whose race date has passed, the row reads
  `unavailable: no active goal`; an active goal with no target time and no projected finish pace
  reads `unavailable: no race line`.
- A missing anchor is never guessed. Without a threshold the zones are empty, the recovery, easy,
  long and tempo rows read `unavailable: no threshold pace`, and VO2max keeps its 5 km slow end
  unclamped; without a race line the VO2max and speed rows read `unavailable: no race line`. When the
  race line's widened 3 km pace or its mile pace is slower than tempo's fast end (or than its own
  widened 5 km pace), VO2max reads `unavailable: no VO2max range is left (the race line's widened 3
  km pace or its mile pace is slower than tempo's fast end or its widened 5 km pace)`.

**Garmin Coach's target, display only.** Each row shows the speed target of the latest running
session of the Garmin Coach workouts mapped to it: Tempo Run (tempo), Easy Run (easy), Long Easy Run
(long run), Recovery (recovery), Speed Repeats and Stride Repeats (speed), VO2 Max (VO2max), Goal
Pace Run and Race pace intervals (race pace); hill repeats have none, and a workout with any other
name is not shown. Only an active step with a speed target counts: the first one, except for speed
and VO2max workouts, which show their fastest (a Speed Repeats whose active steps are 3:47-3:59
then 3:09-3:22 shows 3:09-3:22). It prints as `4:05-4:18 Tempo Run 2026-11-12`, to the second and
dated by the workout's local day, or `-`. No pace reads it: with every Garmin target removed, every
computed pace is the same.

**`GET /paces`** serves `as_of`, `zones`, `types` (one row per type, with `anchor_type`,
`relative`, the range, `rpe`, `confidence`, `band_pct`, `status`, `reason` and `garmin`) and
`anchors`: always three entries, `threshold_pace`, `race_line` (its value the race line's 5 km
pace) and `goal_race_pace`, each with its value, label and the race it rests on (date, distance,
time; none for a goal anchor read from the goal's target time), all null when that anchor is not
served. The contract gains `getPaces`, implemented; the
change is additive and `info.version` stays `0.8.0-draft`. research/00 gains REG-36 (the bands and
the zone 1 edge) and REG-37 (the race line for VO2max and speed reps), and spec/05 section 5.2.2 a
dated note on the `race_line` anchor and the `speed` row.

### Smaller fixes

- `runcoach state`'s list of threshold workouts says "within N %" from the served
  `confirm_tolerance` (3 % today) instead of a fixed 3 %.
- The threshold entry's description, in the contract and the API, no longer says every threshold
  workout confirms the threshold: none moves it, those within `confirm_tolerance` of the threshold
  before them confirm it, and those of the last `workout_check_days` days are listed.
- `GET /metrics/response` serves `b_used`, the endurance exponent its races were converted with,
  and `b_fallback_reason`, why that is the population 1.06 when it is (the threshold entry's
  reasons); both are null when the threshold cannot be read (`tied_unavailable` set). A load chart
  that cannot be built, where `GET /state` fails, converts with 1.06 and serves `b_unavailable`.
  The contract's `ResponseMetrics` gains both as required, nullable fields; `runcoach response`
  does not print them.
- `POST /courses/from-run` answers 404 `session_not_found`, not a 500, when the run is deleted
  between its two reads.
- A run course added without a name takes the run's name stripped (a name of spaces only gives the
  date alone), and the default name is cut to 200 characters, the most a given name may hold; a
  given empty name (`""`) takes the default too, as an absent or null one does.
- The threshold workout route tests read the confirmations `GET /state` serves.

## 2026-12-03 through 2026-12-04 — Sprint 033: Threshold pace from converted races, and a run course's name and missing course

A run course added without a name is named by the run's local date and name;
stored run courses keep their names. A run named "Run" on 2026-06-06 (the day in
`athlete_timezone`) is now stored as "2026-06-06 Run", so `runcoach course` and `goal set`'s "course kept"
line tell runs apart; a run with no name is named by its date alone.

`GET /goal` and `PUT /goal` serve `course_missing`: the goal's stored course id when the store holds
no course with that id (a store restored from a copy taken before the course was added), else null.
Such a goal is projected flat, as before, and now says so: `runcoach goal` prints `Course missing: <id>
is not in the store; the projection is flat (runcoach goal course --clear detaches it)` under the
head. A `goal set` with the same race date and distance keeps the link, so a store that gets the
course back gets its hills back, and prints `course missing: <id> (not in the store; the projection
is flat)` last instead of `course kept: None`; a new date or distance drops it. `PUT` and `DELETE
/goal/course` serve `course_missing` null. The field is added to the contract's `GoalContract` as a
required, nullable field; the contract's version rises with the threshold change below (see Migration
required). `runcoach goal set --help` no longer shows
RST double backticks.

### Threshold pace from races converted to a 60-minute pace

`GET /state`'s threshold pace is now the pace you could race for an hour, worked out from your
tagged races of 20 minutes to 2 hours (it was 20 to 60 minutes, taken as run). Each race enters at
the pace it would hold for 60 minutes along Riegel's line, `pace * (3600 / duration) ** (1 - 1 / b)`:
a 20-minute 5K converts slower than it was run, a half marathon faster. The b is today's endurance
exponent, the `riegel_exponent` entry served in the same response, when it is fitted, at least 1 and
labelled `medium` or `high`; otherwise every race converts with the population 1.06, and the entry
says why. One b serves the whole read, so when b moves, past values move with it.

Why: 12 of the 17 efforts behind the old 4:25/km were Garmin Coach workouts, and 7 of them Goal Pace
Runs targeted at the half's goal pace, so the threshold echoed the goal pace it is meant to check.
Threshold workouts no longer set the value. A qualified workout within 3 % of the threshold before it
confirms it: the value stays, the error narrows by a quarter of a race's weight, so the next race
moves the value less, and the label cannot rise above the label just before the workout (only a race
raises it). A workout more than 3 % off,
or before any race, changes nothing. The workouts of the last 6 weeks are listed beside the estimate
with their counted time, GAP pace, Garmin speed targets, whether they confirmed and how far off the
threshold they ran. A workout alone gives no threshold: before the first race the estimate is
`no_qualifying_effort`.

The tied band in `GET /metrics/response` (`runcoach response`, F038) now reads this converted
threshold just before each run, so a week whose runs had no race in the months before reads
`threshold_low` with no tied band, even where workouts used to give one. On the athlete's store of
2026-12-03 every week from 2026-06-01 to 2026-11-23 reads so; eight of them (2026-09-07, the six
weeks from 2026-09-21 to 2026-10-26, and 2026-11-16) showed a tied band before. Nothing saved
changes.

### Migration required

`contracts/openapi.yaml` `info.version` rises from `0.7.0-draft` to `0.8.0-draft`: a breaking change
to `GET /state`. `functional_threshold_pace.efforts` now holds races only; its `kind` enum is `race`
alone and its `active_blocks`, `admitted_by` and `workout_name` fields are gone. `excluded` keeps
`admitted_by` and `workout_name`; `active_blocks`, which `excluded` never served, is no longer served
anywhere. A qualified workout is in neither `efforts` nor `excluded`: read it in the new
`confirmations` (every qualified workout, oldest first, with `confirmed`, `off_by` and
`label_before`) and `workout_check` (the last 42 days, newest first, with `counted_s`, `targets`
and `vs_threshold`). Each effort gains `held_pace_s_per_km`, its 60-minute pace. The entry gains
`b_used`, `b_source` (`fitted` or `population`), `b_fallback_reason`, `confidence_capped` and
`confidence_from_error`; `parameters` gains `held_s`, `band_min_s`, `band_max_s` (7200),
`population_b`, `confirm_tolerance`, `confirm_noise_factor` and `workout_check_days`. A client reading
workouts from `functional_threshold_pace.efforts` reads them from `confirmations` or `workout_check`
instead. Nothing is stored: restart `runcoach-api serve` and the next read serves the new value.

## 2026-11-29 through 2026-11-30 — Sprint 032: A goal race's course, the response-rules pin, and the build-up report's leftovers

`runcoach buildups`: a resting-HR window with no stored reading at all now prints
`no resting HR stored for these days` instead of `too few days (0 days)`; a window with 1 to 6 days
keeps `too few days (N days)`. Days synced before the API read resting HR stay empty, because `sync`
starts at the newest stored item; re-sync them once with `runcoach sync --since <first empty day>`.

`runcoach buildups` judges a race before 2023 against the undated anchor threshold HR (169 bpm,
`source: anchor`, `out_of_period` in the run's saved load body), because no dated threshold HR is
stored for those years. On the athlete's store the report lists 13 races before 2023, the ones
inside a build-up (11 `real`, 1 `below`, 1 `unknown`), out of 21 race-tagged runs before 2023; every
`real` or `below` label is the same for any threshold from 157 to 178 bpm.

The `GET /metrics/response` description and spec/03 section 3.6 now name the build-up report beside
`GET /state`'s economy entry as the readers of the weekly fixed-band HR and EF; nothing reads either
for a decision.

CI runs the test suite in parallel (`pytest -n auto -rfE`), so the failing tests are named in the
summary; the suite floor check reads the merged report unchanged.

A test now pins what the response metrics' summary computes for three uploaded runs under the
current `rules_version`, so a change to the segment, grade or GAP code that moves a steady minute
turns it red until `RULES_VERSION` is raised and the new version's values are written.

### A goal race's course: `runcoach course`, `/courses` and `/goal/course`

F042: the goal projection can be read on the race's course instead of a flat one. Give a course
from the race's GPX file or from a run you recorded on it, attach it to the goal, and `runcoach goal`
prints the projected finish on that course's hills with the course beside it.

**Adding a course.** `runcoach course add FILE.gpx [--name TEXT]` adds a course from a GPX file;
`runcoach course add --run YYYY-MM-DD [--name TEXT]` adds one from the run you recorded that day (the
day in your configured time zone (`athlete_timezone`), so a run at 23:30 there is found on its own date), and `--run`
also takes a session ID. A date with no run prints `no run on DATE`; a date with two or more runs
lists them with their IDs, start times and distances and stores nothing, so add the one you mean by
its ID. `runcoach course` lists the stored courses, newest first. Adding the same file or the same
run again returns the course already stored, under its first name. Courses are not deleted.

**What a course holds.** Its length, climb and descent (counted with the same 1 m hysteresis as a
run's), net elevation change, and its hill ratio: the grade-adjusted distance per metre of course,
priced point by point on the same Minetti curve that grade-adjusts every run, over a 5 m grid
graded within 25 m either side. A GPX course also serves the share of its length that was filled in
between points more than 50 m apart and the share priced at the clamped grade (past 45 %). A run
course is a copy taken when it is added: deleting or re-importing the run later leaves the course,
and any goal pointing at it, unchanged.

**What a course refuses.** A GPX file that is not GPX, carries a DTD or an entity, has fewer than
two distinct points, a point without an elevation (`ele`) or with an impossible coordinate, or a
length over 250 km is refused with a 422 naming the reason, and nothing is stored. A file over the
upload ceiling is a 413. A run over 250 km is refused the same way. A run is a course only when its grade-adjusted pace covers the whole run
(the bar a race meets to enter the endurance exponent); a run with a stretch it could not grade is
refused naming the graded share, and so is a session that is not a run.

**Attaching it to the goal.** `runcoach goal course FILE.gpx`, `--run DATE|ID` or `--course-id ID`
attaches a course to the active goal, adding it first when it is new; `--clear` detaches it. A
course more than 5 % longer or shorter than the goal distance is refused, naming both lengths:
probably the wrong file or the wrong race. Within 5 %, the course is fitted to the goal distance.
`runcoach goal preview half --course FILE.gpx`, `--run DATE|ID` or `--course-id ID` previews a goal
on a course (a new file or run is stored as a course; an existing ID writes nothing).
`runcoach goal set` with the same date and distance keeps the course and prints `course kept`; a
different date or distance drops it and prints `course dropped`.

**How the projection reads a course.** The finish is read off the endurance line at the course's
grade-adjusted distance (the goal distance times the hill ratio), the way every hilly race entered
the line, at its own grade-adjusted distance, and the pace is that time over the goal distance. Below
the line's bar, the closest race is chosen by the goal distance, so it is the race the flat
projection uses and hills only add time, and it is scaled to that same grade-adjusted distance. So a
hilly course costs a little more than the flat time times the ratio, because the effort is also longer on the endurance
curve. The confidence label's calibrated range still reads the goal distance (a hilly marathon is
still a marathon), and the check against 1.5 times the longest race reads the grade-adjusted
distance. A course adds no width to the range, and neither does a flat goal or a share of
filled-in points: the course's facts are printed instead, ending with what the hills add in time
and as a share of the flat time. With a course, the assumptions list starts with `hills_by_grade_only`
in place of `flat_course`.

Hills are priced by grade alone: a trail or technical course reads faster than it runs, and a GPX
file's elevation can inflate the climb, so compare the printed climb with the race's published
figure. A net-downhill course is priced on the same curve and may read fast; the net change is
printed beside it. Altitude, heat and wind are not modelled: heat and wind stay listed in the
assumptions (`cool_conditions`, `still_air`), and altitude is not listed.

**API.** `POST /courses` (multipart GPX), `POST /courses/from-run` (`{"session_id", "name"}`),
`GET /courses` and `GET /courses/{id}` serve the `Course`. `PUT /goal/course` (`{"course_id"}`) and
`DELETE /goal/course` attach and detach, serving the goal. `POST /goal/preview` takes an optional
`course_id`. The pace target serves `course` (null without one) with the course's figures,
`d_eq_m`, `hills_add_s` and `hills_add_fraction`; a `PUT /goal` re-set serves `course_carried`
(true, false, or null when the old goal had no course). `PUT /goal`, `PUT /goal/course` and
`DELETE /goal/course` answer 409 `goal_changed` and store nothing when the active goal changed while
they ran; for `PUT /goal` that includes a course attached to or detached from the active goal
meanwhile. `GET /sessions` takes an optional `on=YYYY-MM-DD`, the sessions that started on that day
in `athlete_timezone`; without it the list is unchanged, and a malformed date is a 422. A
`course_elevation` or `environment` sent with the race is still refused, now with "a course is
attached with PUT /goal/course; conditions are not modelled yet".

**Upgrading.** Restart `runcoach-api serve` to get the routes. Against an API started before this
release, `runcoach course`, `course add`, `goal course` and `goal preview` with `--course`, `--run`
or `--course-id` print `Error: this API has no /courses: it is older than courses (or ignores GET
/sessions?on=); update runcoach-api and restart it` and exit 1.

**Under the hood.** The goal projection module now takes the official distance and the distance
the line is read at as two arguments; without a course they are equal and every figure is
unchanged, and the earlier projection tests pass as they were. GPX files are parsed with
`defusedxml` (a new runcoach-api dependency), because the standard library's XML parser expands
internal entities. The altitude smoothing window moved from the session gate into a metrics
module both the gate and the course read; its value is unchanged. The store gains a `courses` table
and a nullable `course_id` on goals, added on first start.

## 2026-11-26 through 2026-11-27 — Sprint 031: Build-up report, and the full suite in parallel

### Build-up report: `runcoach buildups` and `GET /metrics/buildups`

F041: `runcoach buildups` prints each training build-up since 2019, oldest first: how far the load
rose, the heart rate and efficiency at 4:45-5:15/km near its start and near its peak, the resting
heart rate at both ends, the races along the way and how it ended. `GET /metrics/buildups` serves
the same rows. The report is a description to check against memory: nothing reads it, so no state,
chart, estimate, goal or saved value changes, and nothing compares one build-up with another.

**What a build-up is.** On the load chart's daily fitness (CTL), a build-up starts at the lowest CTL
since the search began and counts once CTL is 10.0 or more above it; its peak is the highest CTL
after that. The low point never resets before the climb, so a dip before it stays inside the
build-up. A fall of 5.0 below the peak ends the build-up at its peak, unless CTL is back at the
peak's value within 21 days of the peak, in which case it goes on. A build-up with no such fall yet,
or with a fall still inside its 21 days, is ongoing, and at most one is. The load chart's first 42
days are provisional and are not read. An episode whose back-to-normal day falls strictly between a
build-up's start and its peak, its rebuild having begun before the peak, moves the start to that day
(`cut at episode N`); a build-up lying wholly inside a rebuild is not listed.

**What each block shows.** The first line is `Build-up <start> to peak <peak>: <weeks> weeks`, with
the weeks to one decimal (the route serves `weeks` unrounded); an ongoing build-up adds `ongoing
through <today>`. Then the CTL at the start and the peak, the steepest week (the largest 7-day CTL
rise) and `runs without load`, the runs inside it the chart could not count. **Cost of work** reads
the weekly fixed-band values of `runcoach response` over the weeks from the start's Monday to the
peak's: it compares the median of the first 4 weeks that have a value with the median of the last 4
(the first and last half, rounded down, when fewer than 8 weeks have one), served as `hr_bpm` and
`ef` with the weeks counted and their first and last Monday (the HR median to 2 decimals and the EF
median to 4, so a median of two weeks keeps its midpoint). With fewer than 2 such weeks it reads
`unavailable` and says why: `not saved: run runcoach response fill`, `none with a chest strap at 1 s` or `too
few weeks`. **Resting HR** is the median over the build-up's first 14 days and over the 14 days up
to its peak, one value per day from the settled rows, each end needing 7 days or more (`too few days
(N days)` otherwise). The command prints each cost-of-work end's Mondays under its line (`first:
weeks of <Monday>..<Monday>` and `last: weeks of ...`). An ongoing build-up's last weeks and last
resting window end at its peak, not today, and say so: `last, to the peak <peak>: weeks of ...` and
`, last to the peak <peak>` after the resting HR. **Races** are the runs tagged race from the start to 28 days after the peak,
or to the day before the next build-up starts when that is sooner (while a build-up is ongoing they
run to today instead, so a race more than 28 days after its peak is listed), each served with
`date`, `name`, `distance_m`, `duration_s`, `avg_heart_rate` and `effort`: `real` when the run's heart rate came
from a chest strap and its average is at least 90 % of the threshold heart rate saved with the run's
load, `below` when it is under, and `unknown` without a chest strap or a saved threshold heart rate.
**Episodes:** `during` names those that began from the start to the day before the peak, and `ended
by` those that began from the peak to 28 days after it, with the same next-build-up limit, or to
today while the build-up is ongoing; with none it prints `no episode`, or `ongoing` for an ongoing
build-up.

**Once at the top** the command prints `Load counts running only: rides, swims and other sports are
not in these numbers`: a multi-sport build reads as a lower running build and a cycling block as
rest. It then prints `no episodes recorded` and `no resting HR rows` when the store holds none;
beside `buildups` the route serves `history_provisional`, `episodes_recorded` and `resting_hr_rows`.
When the whole history lies in the load chart's first 42 days (a store whose first run was 30 days
ago, say), no build-up is listed, `history_provisional` is true and the command adds `The whole
history lies in the load chart's first 42 days, which are provisional`. A store with no running at
all is not provisional: it serves an empty list with `history_provisional` false.

**Options.** `--since DATE` lists the build-ups whose peak is on or after it (by default the earlier
of 2019-01-01 and `--until`) and `--until DATE` those whose start is on or before it (today by
default); the route's `from` and `to` do the same. A build-up that began before `--since` is listed
whole. `--since` picks build-ups by their peak, so an ongoing build-up whose peak is before
`--since` is not listed. A `--since` after `--until`, or an `--until` after today, is refused with
the dates named.

**What it cannot see.** Build-ups before 2023 have no cost of work, since the fixed-band values need
1 Hz chest-strap runs. An ending that is not recorded as an episode (travel, an illness) shows `no
episode`.

**On the athlete's store.** Read on a copy of the athlete's store with its episodes and resting
heart rate loaded (clock 2026-11-21), the report lists 12 build-ups, from 2018-10-04 to a peak on
2019-01-27 (listed whole, as its peak is in 2019) to the ongoing one from 2026-03-19, peak
2026-10-25. Three start at a back-to-normal day: 2022-01-01, 2024-02-20 and 2025-07-09. The one from
2023-03-14 has the 2023-07-11 episode `during` it and no ending, and the 2025 one is `ended by` the
2025-10-10 episode.

**Upgrading.** No migration and no new fill: the report reads only what the store already holds (the
saved loads, the saved response values, the resting heart rate rows, the episodes and the race
tags). Restart `runcoach-api serve` to get the route: against an API started before this release the
command prints `Error: the API does not serve build-ups: update it and restart the API` and exits 1.

## 2026-11-20 through 2026-11-21 — Sprint 030: Threshold-tied response band, running economy and durability, and empty response weeks that say why

### Threshold-tied response band, running economy and durability

F038, F039 and F040: `runcoach response` gains a second band tied to threshold pace, and
`GET /state` and `runcoach state` gain two determinants read from the saved run summaries,
running economy and durability. They are computed on read and shown only: nothing reads the two entries
yet, so the pace target's economy and durability adjustments stay off and the goal projection still
lists `no_economy_adjustment` and `no_durability_adjustment`. As with the F037 values, a single week
or run is not a verdict.

**The tied band.** Beside the fixed 4:45-5:15/km band, each week now has a band tied to threshold
pace: 80-88 % of threshold speed, so at a threshold of 4:24/km the band is 5:00-5:30/km (a minute at
5:00/km counts, a minute at 5:30/km does not). Each run is judged on the threshold known just before
it started, so a race never moves its own band, and a week whose runs had different thresholds
judges each run on its own. The band is used only when that threshold is `medium` or `high`. A week
with at least 10 tied minutes gets the median heart rate and efficiency of those minutes; decoupling
stays on the fixed band. The listing's header is now

    Week of     Band min  HR at 4:45-5:15     EF  Runs  Tied band  Tied min  Tied HR  Tied EF         Threshold

`Threshold` prints the threshold the week's runs used (`4:21-4:24` when they used more than one)
with the week's lowest confidence beside it (`medium` below `high`). A week with no tied value
prints one phrase in the tied columns: `run fill` (a run of the week is saved under the older rules;
see the migration below), `no threshold` (no confident threshold was known before its runs),
`threshold low` (the threshold was `low`), `too few minutes`, or `threshold unreadable` (the
threshold could not be read: the fixed band is still printed, and the reason prints once under the
table). A week with a tied value and runs not yet filled prints `(N not filled)` after it. Against
an API older than this release the tied columns are left out and the table is followed by
`Tied band: not served by this API; update it and restart`.

`GET /metrics/response` serves the tied band beside the fixed one: `tied_band`, each week's `tied`,
`tied_unavailable`, and on each run its threshold, the threshold's confidence and its tied minutes.
It reads the threshold rows once per request, and that read recomputes the session features of
every threshold workout and every 20-60 minute race on each request, so the cost grows with their
number (about 0.3-0.4 s each on a fixture store). At the release demo `GET /metrics/response` took
2.6-2.7 s per read on a copy of the athlete's store.

A week whose band minutes hold a saved heart rate or efficiency that is not a finite number (only a
write from outside the API stores one) serves that median null in `GET /metrics/response`, and
`GET /state` reads such an efficiency as `estimate_not_finite` for Economy; before, a number too
large for a float could fail either route with a server error.

**Running economy.** `runcoach state` prints an Economy line after critical speed, for example

    Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6 weeks), trend stable (+0.024, -0.013, +0.037)

The level is the median weekly EF at 4:45-5:15/km (the fixed band of `runcoach response`) over the
last 6 weeks, served when at least 3 of them have a value. The trend compares the level with the 6
weeks before; it reads `improving` or `declining` only when the change is 0.02 or more at three
weekly checks in a row (this week, last week and the week before), and the three changes print in
the brackets, this week first. Confidence is `medium` with 5 or 6 valued weeks and `low` with 3 or
4, never `high`. With fewer than 3 valued weeks the line reads
`Economy: not enough easy-pace running lately (2 of 6 weeks)`. Economy reads the weekly values of
the saved summaries, older rules included, so it needs no fill once every run has a summary; a run
with no saved summary adds nothing to it until `runcoach response fill` saves one (see the migration
below).

**Durability.** After the Economy line, `runcoach state` prints a Durability line, for example

    Durability 2.0 % late-run fade (low, emerging, 3 long runs in 12 weeks), trend improving (-1.00, -1.40, -2.00)

The fade is saved with each run of 90 minutes or more of timer time recorded at 1 Hz with a chest
strap (the run's summary duration stands in when its timer time is missing): the efficiency of the run's first third against its final third, as a percentage of the
first, so a positive fade means the run ended less efficient than it began. It reads only
equal-pace minutes, the steady minutes within 5 % of the run's median steady hill-adjusted pace, and
each third needs at least 5 of them. The thirds are cut on the run's elapsed time, pauses included.
So a workout inside a long run (a fartlek, a progression run) counts through its equal-pace minutes;
its minutes far from the run's usual pace are left out. The level is the median fade of the last 12
weeks' long runs, served with 3 runs or more; the trend reads `improving` (the fade shrinking) or
`declining` only on a move of 1 point held at three weekly checks. Durability is always `low` and
flagged emerging. Races are left out: the race tag is read live, so untagging a race in Garmin
Connect and running `runcoach sync tags` moves it in at the next read, with no refill. Heat reads as
fade: a hot long run fades more, and nothing here adjusts for it. With fewer than 3 long runs the
line reads `Durability: not enough long runs lately (2 in 12 weeks)`.

`GET /state` appends `running_economy` and `durability` to `determinants`, after critical speed;
the other entries keep their positions. Against an API older than this release `runcoach state`
prints `Economy: not served by this API; update it and restart` and
`Durability: not served by this API; update it and restart`.

**Time zones.** The API and the CLI now read only the time-zone data packaged with them (the
`tzdata` package, 2026.3 or later), on every platform. Before, Linux read the system's database
first, and one older than British Columbia's move to permanent UTC-7 gave America/Vancouver UTC-8
after 2026-11-01. Now America/Vancouver after 2026-11-01 reads UTC-7 on Windows and Linux alike.

### Empty response weeks say why

`runcoach response` now says why a week has no heart rate. A row whose values print as `-` ends
with a short note, two spaces after its last column:

- `no running`: the week holds no running session;
- `N runs, none with a chest strap at 1 s`: every run of the week was recorded with wrist heart
  rate or not at 1 Hz (one run reads `1 run, none with a chest strap at 1 s`);
- `N runs not saved; run runcoach response fill`: N of the week's runs have no summary yet (one run
  reads `1 run not saved; run runcoach response fill`);
- `too few minutes`: the week's chest-strap runs hold fewer than 10 band minutes between them, or a
  1 Hz chest-strap run had no steady minute.

As before, a week whose runs were all wrist HR or not 1 Hz shows 0 runs; its row now names why,
for example `4 runs, none with a chest strap at 1 s`. `Runs` still counts the computed runs with at
least one band minute. A week with values prints no note, and the tied columns are unchanged: a week
with too few minutes in both bands prints `too few minutes` in the tied columns and again as the
note. Against an API older than this release the rows print as before.

`GET /metrics/response` gives each week a `reason`: null when the week's values are served, else
`{kind, runs}`, with `kind` the first that holds of `no_running`, `not_saved`, `no_strap_1hz` and
`too_few_minutes`, and `runs` the count the note names. `unavailable` keeps its values and meaning.
The field is additive: `contracts/openapi.yaml` `info.version` stays `0.7.0-draft`, and nothing
needs to be run; restart `runcoach-api` after updating.

### Migration required

First restart `runcoach-api serve`: a server that is already running keeps the old code until it
restarts (the athlete's server runs the editable install), and serves neither the tied band nor the
two entries. Then run `runcoach response fill` once, against the restarted API: it saves every
running session's summary under the new rules (rules version 2), writing one for each run that has
none and rewriting each older one, adding the steady minutes and, on long runs, the fade. At the
release demo it took 163 s on a copy of the athlete's store (1,758 runs); a second run took 127 s
and saved the same rows.

Restart the server first: a fill against the old server saves the rows under the old rules again,
and `runcoach response` then still says `Tied band: not served by this API; update it and restart`.
Do not run `runcoach state` or `runcoach response` while the fill runs: the store uses SQLite's
default rollback journal, a long read blocks the fill's writes, and a blocked run is listed as
failed. If the fill stops partway, run it again: until every run is filled, Economy is computed
from the runs with a saved summary and Durability from the long runs filled so far.

Until the fill:

- a week with a 1 Hz chest-strap run saved under the older rules prints `run fill` in the tied
  columns, or its value with `(N not filled)` once 10 tied minutes are filled; a week whose saved
  summaries are all from runs without a chest strap or not at 1 Hz prints blank tied columns; a
  week whose runs have no saved summary prints blank tied columns and the note
  `N runs not saved; run runcoach response fill`;
- Economy counts only the weeks whose runs have a saved summary, so a store with few saved
  summaries reads, for example, `Economy: not enough easy-pace running lately (0 of 6 weeks)`;
- Durability counts a long run saved under the older rules as not filled, inside its brackets
  (`1 not filled`) or, when too few filled runs remain, as
  `Durability: 3 long runs not filled; run runcoach response fill`; a long run with no saved
  summary is not counted at all, so a store with none saved reads
  `Durability: not enough long runs lately (0 in 12 weeks)`.

The new fields are additive: `contracts/openapi.yaml` `info.version` stays `0.7.0-draft`.

## 2026-11-18 through 2026-11-19 — Sprint 029: Steady-stretch response signals, and the newest not-final days first

- `runcoach resting-hr`: the `Not final:` line now names the not-final days newest first, the 10 newest of them, then ` and K more`, so a day a sync can still settle is no longer crowded out by old days no file will close. The rows above it keep their order.

### Steady-stretch response signals: `runcoach response` and `GET /metrics/response`

F037: each week's heart rate at a fixed easy-steady pace, the efficiency beside it, and decoupling
on each run long enough for it, worked out from the steady minutes of 1 Hz chest-strap runs. The
values are stored and shown only: nothing reads them, no other metric, chart, estimate or goal
changes, and a single week or run is not a verdict. They are for reading the trend over months.

**The band.** The band is 4:45-5:15/km hill-adjusted (GAP, grade-adjusted pace): a minute at
4:45/km counts, a minute at 5:15/km does not. The band is fixed; it does not follow threshold pace.

**A steady minute.** A run is cut into one-minute blocks of its moving time. A minute is steady when
it starts at least 10 minutes into the run, the minute before it and the minute after it each have
a hill-adjusted pace within 5 % of its own, its steepest stretch is no steeper than 3 %, and no more
than a fifth of it is ungraded (so a treadmill run has no steady minute). A pause or a GPS gap
inside a minute, or a stretch with no heart rate, drops that minute and breaks the run of minutes
there: the minutes on either side of it lose that neighbour, so neither can be steady. A pause that
falls exactly between two minutes drops nothing. A band minute is a steady minute whose
hill-adjusted pace is in the band.

**1 Hz recording and a chest strap are required.** Only a run recorded at one record per second
with chest-strap heart rate is computed. Values therefore start where 1 Hz recording starts:
2023-01-27 on the athlete's store. This is by recording, not by date: a run recorded in Smart mode
or with wrist heart rate, whenever it was run, is saved with the status `not_1hz` or
`not_chest_strap` and no values, and a 1 Hz chest-strap run with no counted stretch is
`no_segments`.

**The week and the run.** Weeks run Monday to Sunday in `athlete_timezone`. A week with at least
10 band minutes gets the median heart rate of its band minutes and their median efficiency (EF:
hill-adjusted speed in metres per minute per beat); a week with fewer has neither. Decoupling needs
20 band minutes in one run: it compares the efficiency of the first half of the run's band minutes
with that of the second half, as a percentage of the first, so a positive value means heart rate
rose against pace.

**Saved at every upload.** When a run is stored, by `POST /sessions`, `runcoach import` or
`runcoach sync`, its summary is saved beside it. A run whose summary cannot be saved is stored
anyway, with its records, load and laps, and the API's console window (where `runcoach-api serve`
runs) names it; nothing writes that line to a file, so the lasting signal is the `not_saved` count
in `runcoach response`. The run is counted `not_saved` until `runcoach response fill` saves it. A
fault of the store itself (a locked, corrupt or full database) fails the upload, as it does for any
upload. Deleting a run deletes its summary.

**`runcoach response`.** The command prints the weeks:

    runcoach response [--since DATE] [--until DATE]

With no option it shows the 26 weeks ending with this week. Each week is one line under the header

    Week of     Band min  HR at 4:45-5:15     EF  Runs

A value the week does not have prints as `-`. `Runs` counts the week's computed runs with at least
one band minute, so a week whose runs were all wrist HR or not 1 Hz shows 0 runs, like a week with
no running. Then `Runs with decoupling:` lists each run with a decoupling value (local date, band
minutes, the percentage), or `none`, and a counts line ends the listing:

    Computed N, not 1 Hz N, not chest strap N, no segments N, not saved N, older rules N

When a run in the range has no summary, or one saved under older rules, a last line names
`runcoach response fill`. A date the API refuses prints the API's reason and exits 1; an API older
than this release prints a line saying to update `runcoach-api` and exits 1.

**`GET /metrics/response`.** It takes `from` and `to`, local dates each widened to its whole
Monday-to-Sunday week, and serves the band, the rules version, the weeks, the runs with at least
one band minute and the counts. `to` before `from`, a `from` after this week, a range that runs off
the calendar, a range over 260 weeks or a malformed date is a 422.
**`POST /sessions/{session_id}/response/recompute`** recomputes one running session's summary and
saves it: an unknown session is a 404, a session that is not a run a 422.

### Migration required

None to run: the API adds the `session_response` table at its first start, and
`contracts/openapi.yaml` `info.version` stays `0.7.0-draft`. Runs stored before this release have
no summary, so run `runcoach response fill` once, with the updated API running, to save them. It
sends one request per running session (1,756 on the athlete's store); only the 681 1 Hz
chest-strap runs read their records, and the fill takes about 3 minutes on a store of about 1,750
runs. It prints `Progress: N of TOTAL` every 100 sessions, then one line per
status (`Computed:`, `Not 1 Hz:`, `Not chest strap:`, `No segments:`) and `Failed:`. A session
that fails is listed with its reason and the fill goes on; it exits 1 at the end if any failed.
Running it again saves the same rows.

Restart `runcoach-api` after updating: a server that is already running keeps the old code until it
restarts. Rolling back to a release before this one needs the `session_response` table dropped first
(`DROP TABLE session_response;`), or deleting a run fails on its foreign key.

## 2026-11-11 through 2026-11-14 — Sprint 028: Daily resting heart rate from the watch's all-day files

### Daily resting heart rate from the watch's all-day files

F036: through the day the watch writes all-day files (FIT `file_id.type` `monitoring_b`), and some
carry the resting heart rate Garmin computed for that day. The API now stores it, one row for each
local day of each watch, and `runcoach resting-hr` and `GET /resting-hr` show the rows. The files
arrive by the two routes that already reached the API: the account export's uploaded-files archives
that `runcoach import` reads, and the per-day zip `runcoach sync` downloads. Both counted every
such file as a non-activity file of type `monitoring_b` before. The rows are stored and shown only:
they feed no metric, and a test fails when one starts to read them.

**Which number is which.** A row holds two whole numbers of beats per minute, both the output of
Garmin's own algorithm and not a measurement the app can recompute. `garmin_day_bpm` is the day's
own resting heart rate (the FIT field `current_day_resting_heart_rate`). `garmin_7day_avg_bpm` is
Garmin's average of the last 7 day figures, that day included (the FIT field
`resting_heart_rate`); it is null on a row whose reading does not carry it. `runcoach resting-hr`
prints the first after `day` and the second after `7-day`.

**Settled and not final.** The figure moves during the day: the watch writes it repeatedly, and
closes the day with a reading stamped at its own next midnight. A row whose reading is that closing
one has `state` `settled`. A row from an earlier reading has `state` `not_final`: no file the API
has read closes the day, and the figure may still change. A not-final row is replaced when the
closing reading arrives, in another file of the import or when a later sync downloads that day's
zip again after the watch has uploaded its last file of the day. A sync with no `--since` starts
no later than the day before the last completed sync ended, so it downloads that sync's last day
again. When the sync state file is missing, cannot be read or holds no completed sync, the sync
starts no later than the day before the newest stored run, capture or night, or, in a store that
holds none of them, no later than 29 days before today. `runcoach sync --since <day>` reaches an
earlier day.

**The watch's clock and other time zones.** A row's `day` is the local day by the watch's own
clock: each all-day file records how far the watch's clock stood from UTC, and a reading is dated by
the offset in force when it was written (the row's `utc_offset_s`). No configured time zone is
read. Runs are dated by `athlete_timezone`, so on any day the watch's clock is in another zone (the
row's `utc_offset_s` differs from that zone's offset), the whole of a trip and not only the day of
travel, the two calendars can differ by a day. Nothing joins the rows to runs in this release.

**One row per watch, values as written.** A day on which two watches each wrote a reading has two
rows, one per watch, and both are kept: nothing picks one or averages them. Each row names its
watch (`watch`, for example `fr235` or `fr945_lte`). The level steps across a watch change, so
compare rows within one `watch_serial`, not across two (a replacement watch of the same model has
the same `watch` name); the release marks no such step. The figures are stored as the watch wrote
them: no plausibility range is applied and no figure is changed.

**`runcoach resting-hr`.** The command prints the stored rows:

    runcoach resting-hr [--since DATE] [--until DATE]

Its help gives `--since` as "YYYY-MM-DD: only the rows of that day and later." and `--until` as
"YYYY-MM-DD: only the rows of that day and earlier." Each row is one line, in the API's order:

    <day>  <watch>  day <day figure>  7-day <7-day average>

A not-final row ends in `  not final`, and a 7-day average the row does not have prints as `-`.
With no option the command prints the rows of the newest 30 days that have one, under the line
`Showing the newest 30 of N days` when the rows fall on more days than that; with `--since` or
`--until` it prints every row of the range. Two lines end the listing:

    Rows: N (S settled, F not final)
    Not final: <day>, <day>

The first counts every row of the call, printed or not. The second is printed only when a row is
not final: it names the not-final days oldest first, the first 10 of them, then ` and K more`. A
call that finds no row prints one line:

    No daily resting HR rows: they come from `runcoach import` of the Garmin export and from `runcoach sync`.

A date the API refuses prints the API's reason and exits 1.

**`GET /resting-hr`.** The route serves `{"rows": [...]}`: one row per local day and watch, ordered
by day and then by `watch_serial`, every row in one reply (no pagination). It takes two query
parameters, both inclusive, described in the contract as: `since`, "YYYY-MM-DD: serve only the
rows whose day is on or after it."; `until`, "YYYY-MM-DD: serve only the rows whose day is on or
before it." A row holds `day`, `watch_serial`, `watch`, `state`, `garmin_day_bpm`,
`garmin_7day_avg_bpm`, `reading_time` (when the watch wrote the reading, in UTC) and
`utc_offset_s` (the watch's own clock less UTC at the reading, in seconds). A range or a store
with no row serves an empty `rows`. A value that is not a YYYY-MM-DD calendar date is a 422 on
`["query", "since"]` or `["query", "until"]`, and a `since` after `until` is a 422 on
`["query", "since"]`.

**`runcoach import` and `runcoach import-status`.** After its scan the import now decodes every
all-day file of the export that is not in or below another profile's folder (see below), where it
only counted them before. While it does, `runcoach import` prints

    Resting HR files: X of N

each time the count of files decoded has passed another multiple of 2,000, and the final count once
when the job ends past the last such line. The report gains one line, directly before
`Non-activity files: N`:

    Resting HR: N files (days stored S, updated U, unchanged C)

N is the files that held a usable reading. Each file's reading of a day is counted once: under S
when it stored a new row, under U when it replaced the stored row, under C when the stored row
stood. A file can hold readings of two days, so S, U and C can add up to more than N. A file with a
reading gets no row of its own in the report; a file with none stays counted under
`Non-activity files:`. The report of a Garmin export's import prints the line whenever the API
serves `counts.resting_hr`, four zeros included. The report of a Strava import never prints it,
though the API serves the four zeros for that job too.

**`runcoach sync`.** An all-day file with a usable reading is a new outcome with a summary line of
its own, after `No night: N` and printed on every run, 0 included:

    Resting HR: N files (days stored S, updated U, unchanged C)

It is not a failure: it does not change the exit code, and its day is not remembered for a later
run. An all-day file with no usable reading stays on `Not an activity: N`.

**`runcoach ingest`.** Given one all-day file with a usable reading, the command prints one line
and exits 0:

    Resting HR: N days (stored S, updated U, unchanged C)

N is the local days the file holds a reading of, and each is counted once: under S when it stored
a new row, under U when it replaced the stored row, under C when the stored row stood. The line
prints no day and no figure; `runcoach resting-hr` shows the rows. The same file given again reads
every day unchanged. An all-day file with no usable reading is answered as before this release:
the API refuses it with a 400, since it holds no session, and the command prints the reply and
exits 1:

    Error: API returned 400: {"detail":"sport could not be determined: no session or sport message found -- cannot determine sport"}

`--resting-capture` given with an all-day file that holds a usable reading is refused with a 422
and nothing is stored: the command prints the API's reply and exits 1. Given with an all-day file
that holds no usable reading, the reply is the same 400 as without the option.

**Loading the days already on disk.** With the updated API and CLI running, import the whole
account export again, as Garmin delivered it (its runs and resting captures read `Already
stored`), then sync the days since the export was made:

    runcoach import <the export>
    runcoach sync --since 2026-10-10

The export's nights read `Already stored` too when the export has been imported since the release
that added nights to the import: the section "2026-10-21 through 2026-10-22 — Sprint 021: Overnight
HRV from the watch's HRV_STATUS files" below. Otherwise this import stores each night the store does
not hold yet, and that section says what the stored nights change. The daily resting heart rate rows
cause none of that change: no metric reads them.

`<the export>` is the path of the export's zip. Measured on this export (exported 2026-10-10) at
sprint planning, into a store with no resting heart rate rows, the import should give these counts,
named as `GET /imports/{import_id}` serves them:

- `progress.monitoring_files_total` 32,234, so the last progress line reads
  `Resting HR files: 32234 of 32234`;
- `counts.resting_hr.files` 18,499 and `counts.resting_hr.days_stored` 2,847;
- `counts.resting_hr.days_updated` plus `counts.resting_hr.days_unchanged` 15,654: how the two
  divide depends on the order the files are read in, their sum does not. The report line reads
  `Resting HR: 18499 files (days stored 2847, updated U, unchanged C)` with U and C adding up to
  15654;
- `counts.non_activity.monitoring_b` 15,628, the all-day files with no usable reading together with
  those not read. `runcoach import` prints only the total over all file types on
  `Non-activity files:`; the count by type is in the served report;
- no all-day file under `Failed:`.

A second import of the same export should end its report line
`(days stored 0, updated 0, unchanged 18501)` and leave every row as it was. These counts are what
this export gave when measured; the release demo records the import's own numbers. Decoding the
all-day files took about 20 minutes when timed alone, and the import took about 66 minutes before
this release.

**Eight days stay not final.** On this export eight days have no closing reading in any file, so
their rows stay `not_final` for good: 2019-06-07, 2020-01-05, 2020-07-22, 2020-08-15, 2020-12-25,
2022-11-13, 2023-01-02 (the `fr235` row; the `fr945_lte` row of that day is settled) and
2023-04-03. `runcoach resting-hr` names them on its `Not final:` line. After the import a ninth
day is not final, 2026-10-10, the export's last day; the sync above should settle it.

**Four settled days differ from Garmin's own daily table.** The export also holds Garmin's own
table of daily resting heart rates. The app never reads that table, so no rule can mark a row that
disagrees with it. Measured against it at planning, the days that have both a settled row and a
table value agree with the table on both numbers, but for five. One of the five is a day with rows
from two watches, where the table holds the newer watch's figures. The other four are `settled`
rows that differ from the table and carry no mark:

- 2019-03-07: the watch's clock was about 10.9 hours off UTC that day.
- 2021-12-30: one file written just before midnight carries a clock a few minutes from UTC, with no
  time-zone move.
- 2022-11-08 and 2022-11-18: the watch's time zone moved just after the closing reading.

**Another profile's files are not read.** A Garmin account export can hold a second profile's
uploaded files, in a folder named for that profile. An all-day file in or below a folder named for
another profile is counted, in `counts.non_activity` as before this release, and never read for a
reading, zipped or loose, at any depth below the folder. The folder in the export is the only thing
that tells those files from yours: nothing inside an all-day file says whose it is. So import the
whole export, never a zip taken out of it. A zip taken out of another profile's folder and imported
by itself is read as yours, and a reading in it is stored as your row with nothing to mark it.
`runcoach sync` uploads only what your own Connect login downloads.

**A damaged all-day file is reported failed.** An all-day file the decoder cannot read to its end
is no longer passed over as a non-activity file: its day's reading may be lost, so it is shown.
`runcoach import` lists it under `Failed: N`, as `<entry>  <status>  <detail>` with the decoder's
reason, and its report counts it in `counts.failed`. `runcoach sync` prints a `Failed:` line for it
and exits 1. The line says `later runs do not return for it: it would fail the same way again`: no
later sync moves its start back to reach the file. A later sync whose range still covers the file's
day downloads it again and fails on it the same way. The statuses `POST /sessions` answers are
under Migration required below. On this export no all-day
file is damaged: every one decodes to its end.

### Fixes

- **A date field the decoder cannot convert is now a 400, not a 500.** A file with a local date-time
  field whose raw value is exactly `0x10000000`, or a date field after `file_id` written as an array
  or a string, is answered with a 400 `file could not be parsed: the decoder refused a field value:
  ...` on every upload route (`POST /sessions` for activities and all-day files alike, with or
  without `runs_and_captures_only`, and `PUT /sessions/{id}/laps`), and nothing is written. It was a
  bare 500. `runcoach import` of a Garmin export lists such a file failed with status 400, where it
  had no status before. A `file_id.time_created` of that shape is refused by the `file_id` screen,
  as before this fix: `runcoach import` lists the file failed with no status and the detail
  `file_id could not be read: ...`, and `POST /sessions` answers a 400 with that detail with
  `runs_and_captures_only` and the 400 above without it.

### Migration required

- **Update the API and the CLI together.** `contracts/openapi.yaml` `info.version` is now
  `0.7.0-draft` (was `0.6.0-draft`). `POST /sessions` now reads a watch's all-day file
  (`monitoring_b`) for the daily resting heart rate the watch wrote and answers a file that holds a
  usable reading with a 200 `IngestRestingHr` body, with or without `runs_and_captures_only`.
- **An older CLI against the updated API.** A CLI from before this change knows only the skip body
  at a 200. Its `runcoach sync` reports each all-day file with a reading as failed ("API returned
  200 with an unknown skip reason None"), goes on with the sync and exits 1; the API has stored the
  file's rows all the same. It counts the failure as temporary and remembers the oldest such day,
  so a later sync without `--since` starts from that day or earlier and fails on the same files
  again. It prints "Starting at <day>: a failed item on that day" only when that day is earlier
  than the start the store alone gives and the day before the last completed sync ended is not
  earlier still. A sync given a `--since` starts where it is told: it does not offer the files of
  earlier days, and it fails the same way on each such file in its own range. So each sync whose
  range holds an all-day file with a reading exits 1 until the CLI is updated. Its
  `runcoach ingest` of an all-day file with a reading ends in a `KeyError: 'session_id'` traceback;
  the API has stored the file's rows all the same.
- **The updated CLI against an older API.** `runcoach sync` reads the served contract before its
  first upload and stops, with nothing uploaded:

      Error: the API does not store daily resting HR: update it and restart the API

  `runcoach resting-hr` stops with exit 1:

      Error: the API does not serve daily resting HR: update it and restart the API

  `runcoach import` runs as before and prints neither the `Resting HR files:` progress lines nor
  the `Resting HR:` report line.
- **A damaged all-day file is now refused, not skipped.** With `runs_and_captures_only`, a
  `monitoring_b` file the decoder cannot read to its end used to be skipped as `non_activity`
  from its first bytes alone. It is now a 400 (or a 413 when it exceeds a decode ceiling) with the
  decoder's reason, so a day whose reading may be lost is visible; a sync counts it failed and
  exits 1. No later sync moves its start back to reach the file; one whose range still covers the
  file's day downloads it again and fails on it the same way. The exception is a file with extra
  bytes after its end (after its
  CRC): the API answers it with a 500, as it does for an activity with the same tail. A sync counts
  such a file failed, exits 1 and remembers its day, so a later sync without `--since` starts from
  that day or earlier and offers the file again. A `monitoring_b` file that decodes and holds no
  usable reading is skipped as before.
- **The other changes are additive.** `GET /resting-hr` is new. `GET /imports/{import_id}` gains
  `counts.resting_hr` (`files`, `days_stored`, `days_updated`, `days_unchanged`) and the progress
  fields `monitoring_files_total` and `monitoring_files_processed`; a job stored before this
  release, and a Strava job, serve 0 for each of them.

## 2026-11-09 through 2026-11-10 — Sprint 027: Breakdown episodes, and a named 409 for a damaged saved load

### Breakdown episodes

F035: you can now record each time training broke down, so a later model can tell a load injury
(a sign of how much load you can absorb) from illness, an accident or an existing condition.

- **What an episode records.** The first day it broke down (training stopped or was cut back),
  the day the rebuild began (the first walk-run or deliberately reduced run), the day training was
  normal again, the cause (`load_injury`, `existing_condition`, `illness` or `accident`), the body
  site (`calf_achilles`, `plantar_foot`, `hamstring`, `knee`, `hip_pelvis`, `back_nerve`, `ankle`
  or `other`), the onset (`stopped` or `cut_back`), where the dates came from (`notes` or
  `memory`) and a note of up to 2000 characters. Only the first day and the cause are required;
  the rebuild and back-to-normal days can stay empty. Episodes may overlap. A date after today, or
  dates out of order (a rebuild before the first day, back to normal before the rebuild), are
  refused with the reason.
- **Entering them.** `runcoach episodes add --first-day 2021-09-18 --rebuild-start 2021-11-06
  --cause load_injury --site calf_achilles --onset stopped --dates-from notes --note calf` stores
  one; `runcoach episodes list` shows every episode by first day, an empty back-to-normal day as
  `open`; `runcoach episodes edit <id> --back-to-normal 2021-12-19` changes only the options given,
  and each `--clear-*` flag (`--clear-rebuild-start`, `--clear-back-to-normal`, `--clear-site`,
  `--clear-onset`, `--clear-dates-from`, `--clear-note`) empties one field; `runcoach episodes
  delete <id>` removes one. The API serves the same through `/episodes`.
- **Suggestions.** `runcoach episodes suggest [--since YYYY-MM-DD]` lists spans that look like a
  breakdown, for you to confirm: a run note that mentions an injury, pain or illness word (calf,
  sore, knee, flu, physio, first run and the like), and a gap of 14 days or more between two run
  days. An entered episode covers the days from 14 days before its first day to 14 days after its
  back-to-normal day: a note on one of those days is left out, and so is a gap that reaches into
  them, the whole gap. Then the notes and gaps that are left, within 14 days of each other, are one
  suggestion, so a note just inside an episode no longer pulls a later breakdown out of the list
  with it. While the back-to-normal day is empty, the rebuild start counts in its place (or the
  first day, if that is empty too), so an episode `runcoach episodes list` shows as `open` stops
  hiding suggestions 14 days after that day; enter a back-to-normal day to hide the whole break. `--since`
  shows only suggestions that end on or after that day. The notes come from your Strava runs (name, description and private note), stored by
  `runcoach import` of the Strava export; with no Strava export imported, only run gaps are
  suggested and the command says so. A suggestion is not an episode: nothing counts until you enter
  it.
- **Nothing else reads episodes yet.** State, the load chart, saved loads and the goal serve the
  same bodies before and after episodes are entered, apart from the fields that move with the clock
  on every read.

### Fixes

- **A damaged saved load now says how to repair it.** When a run's saved training load cannot be
  read, `GET /sessions/{id}/load` answers 409 saying so and naming the repair,
  `POST /sessions/{id}/load/recompute`, instead of a bare 500 (or, for a saved body of JSON `null`,
  a 404 saying there was no saved load). Reading it changes nothing. To
  repair it, run `runcoach loads recompute`, which recomputes and replaces the saved load of every
  running session through that route, or call the route for the one session; a damaged load on a
  session that is not a run (which `runcoach loads recompute` skips) is repaired only by the route.
  The repair also works on a saved body nested too deeply for the JSON reader; before this
  release the recompute answered 500 on one.

### Migration required

None to run: the API adds the `episodes` table at its first start; `info.version` stays
`0.6.0-draft`.

## 2026-11-05 through 2026-11-06 — Sprint 026: The Strava archive, its non-runs out of load, and critical speed held without a short race

### Critical speed

F034 changes two of critical speed's rules (spec/04 section 4.3.6; register row REG-34, history entry H-50).

- **`high` needs a short race at the 2-5 minute end.** The label still counts the stretches kept
  from short races (tagged Race, 30 minutes or less, not admitted as a workout): none `low`, one
  `medium`. Two or more now read `high` only when one of them is the 2, 3 or 5 minute stretch;
  otherwise the label is held at `medium`, because a training run at the short end can read critical
  speed 1-2 s/km fast. CS, D′ and their intervals do not move. `GET /state` serves
  `label_held_at_medium` on the `critical_speed` entry: `true` when held, `false` on any other
  fitted entry, `null` when the entry is unavailable. `runcoach state` prints a line right under the
  CS line when it is held; an older API without the key prints none.
- **The far-off cut drops from 15 to 4 s/km.** A fit is refused, `longest_far_off`, when its
  20-minute stretch runs more than 4 s/km slower than the next-longest predicts (4.00 passes);
  `parameters.far_off_s_per_km` serves 4. The 15 s/km cut had refused no Sunday since 2023. At the
  ruling, every 20-minute stretch the athlete had called not all-out or controlled ran 5.15 s/km or
  more over. At the release demo the athlete also called not all-out the 20-minute effort behind the
  Sundays 2026-08-02 to 2026-08-30, which runs 3.40-3.44 s/km over: inside the 4 s/km cut, so those
  weeks still serve critical speed, which likely reads slow. Revisiting the cut is IDEA-220.
- **The athlete's critical speed is not served at this release.** The window ending 2026-11-04 has a
  far-off excess of +10.04 s/km, so `runcoach state` shows critical speed refused as
  `longest_far_off`, with the excess and the stretches, where the last release showed 4:29/km `low`. Threshold pace, the endurance
  exponent and the goal routes do not read critical speed and are unchanged.

### Strava import

F030: `runcoach import PATH` and `POST /imports` take the archive Strava's "Download your data"
sends, as they take a Garmin export. An archive with `activities.csv` at its root, or whose only
top-level entry is one folder holding it, is read as a Strava archive, and its import is served
`source` `strava`; every other archive, and every import stored before this release, is served
`garmin`.

**What it keeps.** Every row of `activities.csv` whose `Activity ID` parsed and is not a repeat of
an earlier row's, whatever its type or outcome, is kept in the new `strava_activities` table with
every column as the text the CSV holds (a repeated column name's
second copy keyed `<name> (2)`, an empty cell as `""`). `GET
/strava-activities/{activity_id}` serves one row with its `columns`. A row is linked to the stored
session of any sport that starts on its `Activity Date` to the second; with two there, to the one
whose distance is within 1 % of the row's `Distance (2)`, else the row is `ambiguous` and links
nothing. A running row with no session at its CSV start is linked by its FIT file's own start
(`attached_by_file_start`). One row links one session. `GET /sessions/{id}` gains
`strava`: the linked row's `activity_id`, `activity_type`, `name`, `description`, `private_note`,
`match` and `warnings`, or null. A linked row whose session's distance is more than 1 % off carries
the warning `distance_differs` and stays linked. Strava's own scores (`Relative Effort`, `Training
Load`, `Intensity`, `Perceived Relative Effort`) are stored and served, and nothing computes with
them.

**What it stores.** A `Run`, `Trail Run` or `Virtual Run` row whose FIT file (gzipped or not)
matches no stored session at either start is stored as `POST /sessions` would store the file
(`stored`), rows oldest first by `Activity Date`; a file the store already holds under its device
and start is `already_stored` and linked there. A running row whose file the watch recorded as
another sport is stored as a run (`stored_retyped`): named from the row's `Activity Name`, flagged
`sport_retyped_by_strava`, the watch's sport and profile name kept in its provenance. Every reader
reads a `stored_retyped` session as a run, as it reads any running session: its load, critical
speed, threshold pace and the endurance exponent. Nothing reads the flag, so a ride a future export
types `Run` would enter them too.

**What it skips.** A run whose file is GPX or TCX is kept as a row and not stored (`not_fit`), and a
run with no file is `no_file`. A multisport file (more than one `session` message, as
a triathlon's) in a running row stores nothing and is reported `multisport_not_stored`.
A row of any other type is kept and its file never read: linked when a stored session starts on
its second (and then `attached`, like a running row), otherwise `not_running`. The Race tag is not in the archive (its `Competition`
column is empty on every row), so race tags still come from Garmin Connect through `runcoach sync
tags`; reading them from Strava is IDEA-196.

**What fails.** A row that does not parse, repeats an `Activity ID`, or names a file that is
missing, does not decompress or decode, holds no `session` message, or expands past 50 MB (status
413) is `failed`, and the next row is read; a failed row keeps any link it had. A row with more or
fewer cells than the header is `failed` on every import, also when its first cells equal the ones
stored. An `activities.csv` over 50 MB, not UTF-8 or missing a required column fails the job naming
the cause, before any row is written.

**Another athlete's export is refused.** The first Strava import whose archive holds `profile.csv`
with an `Athlete ID` records that id in the store (the new `strava_athlete` table). A later export
whose `Athlete ID` differs fails the job before any row is written, and `runcoach import` prints
the error naming both ids and exits 1. An id of digits is compared by its value, so `01347737`
is the same athlete as `1347737`. The id is recorded when it is first read, before any row, so it
stays recorded even if that import then fails. An export with no `profile.csv`, or with an empty
id, is imported as before and records nothing.

**Importing again.** The same archive again, with no session stored in between, changes nothing but
its `failed` rows: every other row reads `unchanged`, and every table but the import's report is
unchanged except the `failed` rows' `import_id` and `updated_at`, which become the new import's (an
edited copy of the athlete's archive with one row repeated printed `failed 1, unchanged 3325` on
its second import). A `failed` row is processed again on every import. An unlinked one is matched
again and its file read again, so a file added since or an error that has passed clears it; a row
that still fails is reported `failed` and listed again. A linked one reads no file: it keeps its
link and reads `updated`, its outcome back to the one its link gives and its distance warning
checked again (a row that no longer parses is `failed` again, its link kept). A newer
export replaces a changed row's cells and keeps its link (`updated`); a row absent from it is marked
`deleted_in_strava`, unlinked and kept, and reported once; an unlinked row whose cells changed is
matched again. An unlinked row whose cells are unchanged is matched again by its start time on every
import, reading no file, so a session stored after an earlier Strava import is linked at the next
one (and its load follows the Strava type, below). A row whose `Activity ID` cell no longer parses
cannot be found by its ID, so its stored row reads absent and is marked `deleted_in_strava`.

**An older export unlinks what came after it.** Importing an export older than the last one marks
every row added since `deleted_in_strava` and unlinks it (a run Strava typed otherwise counts load
again); importing a newer export links them again.

**A run deleted in runcoach comes back.** Deleting a session with `DELETE /sessions/{id}` whose
Strava row has a FIT file does not survive the next Strava import: the row's link is cleared and
the file is stored again, with the same session id and its load. To remove such a run for good,
delete it in Strava too, then import a newer export. Making a deletion in runcoach stick is an
idea for later.

F031: **Strava's type corrects load.** A stored running session linked to a Strava row, not
`deleted_in_strava`, whose `Activity Type` is not `Run`, `Trail Run` or `Virtual Run` (a ski, hike,
paddle, stair session, ride, walk or elliptical session recorded on the watch's Run profile) carries
no load. `GET /sessions/{id}/load` serves `session_load`, `hr_trimp`, rtss and srpe
unavailable with the reason `strava_not_running`, and the body's new `strava_activity_id` names the
row (null on every other body). `GET /metrics/load` puts the session in its day's `excluded` group:
it adds nothing and does not mark the day. A declared resting capture keeps
`declared_capture`. The session and its records are unchanged, and it still enters its other
readers (pace features, threshold pace, the endurance exponent, critical speed) as before. Its load
leaves fitness (CTL), though, and the endurance exponent's fitness screen and `GET /goal`'s
`fitness_at_races` read CTL, so their fitness figures can move, and with a large enough load near a
race the screen's verdict too. On the athlete's copy the CTL the screen reads moved by up to 0.55
before the 2019 to 2023 races and by about 0.00001 before the eight races b uses, and
`fitness_at_races` by under 0.000001; b, its `high` label and every race's verdict were unchanged.
Every path that saves a load reads the link, so an upload, the HR-settings recompute and a Strava import give the same body.
Each Strava import ends by recomputing every running session whose saved load disagrees with this
rule (`db.reconcile_strava_load`, through the same replace path as `POST
/sessions/{id}/load/recompute`), so a job interrupted after its rows committed is healed by the
next Strava import. The import's `counts.strava` gains `excluded_from_load` and `restored_to_load`,
and `GET /imports/{import_id}` serves `load_changes`: each session excluded or restored, with its
local date, Strava type, old load and `new_load`, the load a restored session counts again (null on
an excluded one). A re-import of the same archive excludes and restores
nothing.

**To put a session back in load**, change its type to Run in Strava, request a new export and
import it with `runcoach import`: the session is recomputed, counted again and listed as restored.
A row deleted in Strava restores its session the same way.

**`runcoach import`** of a Strava archive prints the Strava counts on one line (`Strava: attached
N, attached_by_file_start N, ...`), then one line per `failed`, `ambiguous`,
`multisport_not_stored` and `deleted_in_strava` row with its local date and Strava name (for a row
that did not parse, its entry and raw cells), then, when a load moved, `Load: excluded_from_load
N, restored_to_load N` and one line per session: `excluded`, its date, Strava type and old load
(`excluded  2018-12-30  Alpine Ski  21.6`), or `restored`, its date, Strava type and the load it
counts again (`restored  2021-02-07  Run  now 0.5`; against an older API, which serves no
`new_load`, the old load as before). A Strava import's progress lines count "activities", not
"activities and nights". It exits 0 when the import completes, failed rows included.

**On the athlete's archive** (a copy of the store, export of 3,326 rows), the import excluded 15
sessions from load by their Strava type, 11 of them with a load, 235.41 in all: Alpine Ski on
2017-01-14 (no load), 2017-03-26 (no load), 2018-02-12 (no load) and 2018-12-30 (21.64); Nordic Ski
on 2019-01-19 (18.46); Hike on 2017-12-31 (no load), 2020-12-20 (29.78) and 2022-08-27 (33.01);
Stair-Stepper on 2021-02-03 (1.77), 2021-02-04 (6.56) and 2021-02-07 (0.50); Kayaking on 2022-11-21
(7.57) and 2022-11-25 (30.69); E-Bike Ride on 2022-11-25 (34.81) and 2022-11-26 (50.62). It stored
two sessions, both `stored_retyped`: Walk Run #4 on 2021-11-10 and Walk Run #5 on 2021-11-12, which
the watch recorded on its Cycling profile, and which now count 21.64 and 26.69 load. It linked one
row by its file's start, the Afternoon Walk/Run of 2023-01-03, and reported one row
`multisport_not_stored`, the St. George 70.3 run leg of 2023-05-06. No row was ambiguous or
failed.

### Migration required

None to run. At its first start the API adds the `strava_activities` table and its one-row-per-session
index, the one-row `strava_athlete` table (empty until a Strava import records an `Athlete ID`),
the `imports` columns `source` and `load_changes`, the `import_files` column
`strava_activity_id` and an index on `sessions.start_time`; existing rows are unchanged. The
`contracts/openapi.yaml` `info.version` stays `0.6.0-draft`; its additions are `getStravaActivity`
(implemented), `Import.source` and `Import.load_changes`, `ImportCounts.strava`, the `files[]`
`strava_activity_id` and the Strava outcomes, `SessionDetail.strava`, the load body's
`strava_activity_id`, and `strava_not_running` in every load reason enum. Update the CLI with the
API: only this release's `runcoach import` prints a Strava import's report.

Rollback warning: an API older than this release, run on a store this release's Strava import has
written, fails or misreads in five ways (each tried with the previous release's code on a scratch
store this release wrote):

- **Every Strava import's report.** `GET /imports/{id}` answers 500 for every Strava import,
  whether or not it excluded a run, since its rows' outcomes (`attached`, `not_running`, ...) are
  not in the older outcome list. The older `runcoach import-status` then prints `Error: API
  returned 500` and exits 1. `GET /imports`, the list, still answers.
- **An excluded run's load.** `GET /sessions/{id}/load` answers 500 for every run excluded by its
  Strava type: the older reason list lacks `strava_not_running`.
- **The load chart.** `GET /metrics/load` answers 500 for any window holding an excluded run's day;
  a window that does not hold one answers.
- **The state.** `GET /state` answers, but its chart counts each excluded run as an uncounted run
  in the running history, so the chart's first day, gaps and marked days, and the fitness the
  endurance exponent's race screen reads, can differ from this release's.
- **A recompute.** `POST /sessions/{id}/load/recompute` (which `runcoach loads recompute` calls for
  every run) rebuilds an excluded run's load without reading Strava, and the run is back in load
  without a word. Moving to this release again does not undo it: the run stays counted until a
  recompute by this release, or the next Strava import (even of the same archive, which then lists
  it as `excluded`), takes it out again.

## 2026-11-01 through 2026-11-03 — Sprint 025: Critical speed and D′ from the run history

### Critical speed and D′ from the run history: `GET /state` and `runcoach state`

F033: `GET /state` serves a third determinant, `critical_speed`, after `riegel_exponent`: critical
speed (CS) and D′ fitted from the best grade-adjusted stretches of the last 90 days of runs, with
D′ inside the same entry (spec/04 sections 4.2.1 and 4.3.6, `research/00` REG-34 and H-49). Unlike
threshold pace and the endurance exponent, it needs no tag to choose its efforts: the stretches are
mined from every run, tagged or not (a tag only leaves out a declared resting capture, and the Race
tag only lifts the label). It is recomputed on every read and never stored.

**What it reads.** Every session that starts in the 90 days ending at the moment asked for (`--as-of`,
else now), measured as elapsed time, so across a daylight-saving change a run leaves an hour off its start's clock time.
A session is left out, with the first reason that applies, when
it is not a run, is a declared resting capture, has stored quality flags that cannot be read or
that say `distance_regressed` or `smart_recording`, or has pace features (F013) that cannot be
computed or that say `distance_regressed`, `smart_recording` or `grade_clamped`. From each run
left, the best grade-adjusted (GAP) stretch is read at 2, 3, 5, 8, 12 and 20 minutes: the farthest
GAP distance over that much counted time. A stretch never spans a pause over 10 s or a moving gap in
the recording; a pause of 10 s or less is spanned and its time is not counted. A run shorter than
a length has no stretch at it.

**The fit.** From 20 minutes down, each length takes the best stretch among the runs not yet used,
so one run supplies at most one stretch. A stretch is dropped when a longer one was run at a higher
average speed. CS is the slope and D′ the intercept of the least-squares line of distance on time
over the stretches kept, each with an 80 % interval (Student's t). The entry is unavailable, its
stretches and the sessions left out still served, when no run can be read (`no_candidate_runs`),
fewer than 3 stretches are kept (`too_few_stretches`), the shortest kept is over 5 minutes or the
longest under 12 (`spread_too_narrow`), the longest kept is more than 15 s/km slower than the
next-longest predicts at b 1.06 (`longest_far_off`, the excess served), or a figure is out of range
(`estimate_not_finite`). No population CS stands in. D′ at or below 0 is served as computed with
`d_prime_not_positive` true.

**The label.** `low`, `medium` or `high` counts the stretches kept whose run is tagged Race, is not
a threshold workout by a listed workout name, and lasted 30 minutes (1800 s) or less: none `low`,
one `medium`, two or more `high`. A stretch from a longer Race-tagged run, such as a marathon or a
5K recorded with its warm-up, does not count, and the interval's width does not set the label. So a
fit from training runs alone reads `low` however narrow its interval. A stretch run below its best
leans CS one way or the other by its length: one longer than the mean length of the stretches kept
pulls CS slow, and one shorter pulls CS slightly fast and shrinks D′; with all six lengths kept that
mean is 500 s, so the shorter side runs up to the 8-minute stretch. As of 2024-11-30, the 2, 3 and 5
minute stretches run 3 % faster would read CS 244.11 s/km and D′ 73.8 m against the served
242.56 s/km and 47.6 m. A small D′, well under 100 m, is a sign the short end was not all-out.

**`runcoach state`** prints a critical speed block after the endurance exponent's, in this form
(the release demo's, as of 2026-11-02 on a copy of the athlete's store, with threshold pace at
4:21/km, 260.56 s/km; the stretches are the same as at planning, as of 2026-10-31):

    Critical speed 4:29/km (80 %: 4:21 to 4:38), low
    No short race among the stretches kept: critical speed likely reads slow, as training stretches are rarely all-out; one short race (30 minutes or less, tagged Race, with its stretch kept) would raise the label.
    Critical speed normally reads a little faster than threshold pace; here it reads 8 s/km slower.
    D' 134 m (80 %: 59 to 209 m)
    Stretch 2:00 at 3:49/km, 2026-10-07 unnamed: kept
    Stretch 3:00 at 3:49/km, 2026-10-16 Speed Repeats: kept
    Stretch 5:00 at 4:01/km, 2026-09-23 unnamed: kept
    Stretch 8:00 at 4:03/km, 2026-10-22 Progression Run: kept
    Stretch 12:00 at 4:08/km, 2026-08-20 Run: kept
    Stretch 20:00 at 4:25/km, 2026-09-30 unnamed: kept

The second line prints for a `low` fit only. The third prints when critical speed reads 1 s/km or
more slower than threshold pace (the difference of the served paces, 268.95 less 260.56 s/km here,
rounded half away from zero); it is absent when threshold pace is unavailable. A dropped stretch
reads `dropped, a longer stretch was faster (20:00)`; each session left out
prints a `Left out of critical speed <date>: <reason>` line saying whether its stored quality flags
or its pace features flagged it, and the sessions that are not runs are counted on one line.
Unavailable, one `Critical speed unavailable: ...` line gives the reason in words and no D′ line
follows. An API from before this release prints `Critical speed: not served by this API; update it
and restart` and exits 0.

**Time.** Reading every run's records makes `GET /state`, and so `runcoach state`, slower, and the
cost grows with the runs in the window: about 12 s on the athlete's store at planning with 49 runs in
the window, on top of about 3 s for the rest of the response, and 20 to 30 s for the whole request
through the server with 50 to 75 runs (measured on a copy of the athlete's store on 2026-11-02).
`runcoach state` therefore waits up to 120 s for `GET /state`, where it waited 30 s. The goal routes
do not read critical speed and are not slowed. IDEA-188 (a per-session features cache) holds the fix.

### Changed

`runcoach goal` and `runcoach state` round their signed percentages half away from zero, so a
-0.05 % gap or residual prints `-0.1 %` as +0.05 % prints `+0.1 %`, and a fitness change of
-0.5 % reads `rose 1 %` as +0.5 % reads `fell 1 %`: a fall and a rise of the same size read alike. A
gap or residual that rounds to zero still prints `0.0 %`, never `-0.0 %`, and a fitness change
that rounds to zero prints `no change over 4 weeks`.

`runcoach goal`'s line for `projection_not_finite` names the goal too: `the projection is out of
range for this goal; check its distance and time, and the races listed`.

`python -m runcoach_api.cli --help` prints the API's usage; it printed nothing and exited 0.

`runcoach state --help` says a race's age in the endurance exponent's window is elapsed time, so
across a daylight-saving change a race leaves an hour off its start's clock time; it said the race
left at the time of day it started.

A Race-tagged run whose stored summary is nested too deeply to decode no longer makes `GET /state`,
`GET /goal`, `PUT /goal` or `POST /goal/preview` fail with a server error: the endurance exponent
reads the summary as unreadable (`summary_unreadable` when the duration has to come from it).

The `State & Metrics` tag of `contracts/openapi.yaml` names the three determinants `getState`
serves. `contracts/contracts-README.md` says that the served `/openapi.json` `info.version` is the
engine's own value, not the contract's: `main.py` passes no `version`, so it is FastAPI's default
`0.1.0`, which equals the package version only while both are `0.1.0`; and that `check_drift.py`
compares neither.

### Migration required

None. The store and `api.toml` are unchanged. `contracts/openapi.yaml` adds the
`CriticalSpeedDeterminant` branch to the `Determinant` `oneOf` and its discriminator mapping, with
its components `CriticalSpeedStretch`, `CriticalSpeedExclusion`, `CriticalSpeedParameters` and
`DPrime`; `info.version` stays `0.6.0-draft`, because the contract already named `critical_speed`
as planned and tells clients to narrow each `determinants[]` entry on `name`. The planned `d_prime`
determinant name is withdrawn: D′ is served inside the `critical_speed` entry. The CLI and API are
released together.

## 2026-10-29 through 2026-10-30 — Sprint 023: A goal race and its projected finish

### The goal race and its projected finish: `/goal` and `runcoach goal`

F032: the athlete sets a goal race and the system projects its finish from the tagged races, with
the range, a label and every reason, so the first owned pace target is served (spec/01 sections
1.2 and 1.4, `research/00` REG-33 and H-47). The projection is recomputed on every read and never
stored.

**Setting the goal.** `runcoach goal set <distance> --date YYYY-MM-DD [--time H:MM:SS] [--name
TEXT]` stores the goal through `PUT /goal`: `runcoach goal set half --date 2027-04-11 --time
1:31:40 --name "Vancouver Half"`. `<distance>` is `5k`, `10k`, `half` or `marathon` (5000, 10000,
21097.5 and 42195 m), or a positive number with `km`, `m` or `mi` in one argument (`13.1mi`, or
quoted `"5 km"`); a zero, negative, bare or unparseable number exits 2 before any request. `--time`
is `H:MM:SS` or `MM:SS`; `--date` is the race day, today or later by the athlete's local calendar (a
past date is a 422, and so is a name holding a lone surrogate, a `\ud800` escape that is not text).
The goal time is the whole time over the distance, not a pace; it is optional.
Setting a new goal supersedes the old one in the same transaction, and nothing deletes a goal.

**Reading it.** `runcoach goal [--as-of DATE]` prints the goal (date, name, distance, goal time,
`(completed)` once the race day has passed), then the projection, in this form (illustrative):

    Goal 2027-04-11 Vancouver Half: 21.1 km, goal time 1:31:40
    Projected 1:32:23 (4:23/km) for today, not race day, 80 %: 1:31:53 to 1:32:53 (4:21 to 4:24/km), high
    Confidence high: from the range, 0.5 %
    Goal time 1:31:40 is 0:00:43 faster than the projection (-0.8 %), outside the 80 % range
    Route: the fitted line through the races used
    b 1.064 (error 0.002), high
    Newest race 2026-09-27 Run
    Fitness now 42, at the races 45
    Race 2026-09-20 Run: 21.1 km in 1:32:10, weight 1.00, -0.2 % against the line, without it 1:32:37 (+0.3 %)
    Largest shift the label reads: 2026-09-20 Run, without it 1:32:37 (+0.3 %)

One `Race` line prints per race used; on the fitted line each also carries the time the projection
would read without that race (the closest-race route has no leave-one-out), and an `Assumes:` line closes the block with the assumptions below in words. With no goal set
it prints `No goal set. Set one with runcoach goal set.` and exits 0.
`runcoach goal preview <distance> [--as-of DATE]` (`POST /goal/preview`) prints the same projection
for any distance without storing anything; with `--as-of` on a past date it backtests a race the
athlete has run, and the `Projected` line names that day in place of today; `--as-of` goes after
the distance, and given before `preview` or `set` it exits 2.
An API without `/goal` and an unreachable API exit 1, as `runcoach state` does.

**The projection.** When the races used clear b's bar (three races by their weights, the longest
GAP-equivalent distance at least twice the shortest), the time is b's fitted line read at the goal
distance, with the 80 % prediction interval of that line (Student's t, as b's own interval) as the
range; the pace per km is the time over the distance. Below the bar the closest race in log distance
is scaled to the goal distance by the population b 1.06: no range, `low`, provisional, and the line
reads `no range: the races do not clear the fit's bar (3 races, the longest at least twice the
shortest)`. With no race used the projection is unavailable and the goal is still served.

**The label.** `high` while the uncertainty, the larger of the range's upper half-width and the
largest leave-one-out shift among the races without which the rest still clear F029's bar (how far the
time moves without one race), is at most 2 %, `medium` to 5 %, else `low`; the `Confidence` line
names which of the two set it, with the figure to one decimal, or to two decimals rounded up when
it is just above 2 % or 5 % (`2.01 %`), so it never reads as the edge the label passed. A race without which the rest fall below the bar still prints its
`without it` time, but its shift does not enter the label. When the rest still count three races
or more but span less than twice the shortest distance without it, that race alone sets the line,
and the label is `low` whatever the uncertainty: the `Confidence` line reads `one race sets the
line: <date> <name> (the other races span less than twice the distance without it)`, and that
race's own line reads `sets the line (its <residual> against the line is no check)` in place of its
residual: the line is drawn close to that race whatever its time, so its residual is near zero but
not zero (`0.0 %` for Chicago in the athlete's set; `-0.4 %` for one half beside 5, 7 and 9.9 km
races). With exactly three races this never applies. It is lowered one step when
fitness now (the load chart's CTL) is more than 30 % below the weighted fitness at the races. It is
`low` whatever the uncertainty on the closest-race route, when b reads below 1, when the distance is
outside 5 km to the marathon, or when the goal is more than 1.5 times the longest race used (a
marathon needs a race whose GAP-equivalent distance is at least 28.13 km, so a hilly race reads
longer than its course). Every reason that holds is printed. The athlete's own
set before the two trail halves are untagged: eight races clear the bar for a half and a marathon
with a wide range at `low`: the range's 6.7 % on the half and 7.5 % on the marathon sets the label,
and the leave-one-out shift of the Chicago marathon is 4.7 % and 7.3 %. After the untag, five 5Ks
and Chicago are left: the half reads 1:30:01 with a 2.1 % range, which measures only the 5Ks'
scatter, and `low`, because Chicago alone sets the line (without it the 5Ks span under twice;
Chicago 3 minutes either way would move the half from 1:29:02 to 1:30:59 at the same range).

**What it assumes.** Every projection lists the same seven assumptions, because none of these inputs
is read: a flat course, still air, cool conditions, no economy adjustment, no durability adjustment,
projected for today and not race day (no plan moves it toward the race), and watch timer time (the
races' times are the watch timer, which an auto-pause shortens; chip time may differ). The
`Projected` line itself says `for today, not race day`; with `--as-of` the projection is for the
day asked, so that line and the assumption read `for <date>, not race day` (the `as_of` the API
used, as a date in the athlete's timezone). A race's distance is the watch's GPS
distance (GAP-adjusted), not the certified course, and GPS in a race usually reads long, which
leans the projection fast: Chicago enters at a GAP-equivalent 42.52 km against a 42.195 km course.
Read at the course distance, the athlete's post-untag half would be 1:30:30 instead of 1:30:01;
those 29 s are the whole difference between the GAP-equivalent and the course distance, of which
the GPS overrun is a part (about 18 s if the watch read 42.4 km: the course distance with Chicago's
grade adjustment kept reads 1:30:19), not the GPS overrun alone. A request
that carries a course profile or conditions is refused with a 422 (`course profile and conditions
are not modelled yet`), not accepted and ignored.

**Age and fitness** are served beside the time, never applied to the time: the newest race used,
fitness now and the weighted fitness at the races. A trail race or a race not run all-out enters by
its tag and reads slow; its residual and its leave-one-out line point at it, and untagging it in
Connect and running `runcoach sync tags --since <its date>` drops it at the next read.

### Changed

`runcoach state` words the fitness screen's line on its own side of the 30 % bar: a race used whose
fall rounds to 30 % reads `fell just under 30 % over 4 weeks`, and a race left out `fell more than
30 % over 4 weeks`; only a fall of exactly the bar reads `fell 30 %`. When the race count and the
distance spread both fall short of b's bar, the population line names both: `2 races in the last
1095 days, too close in distance; 3 are needed and the longest must be at least twice the shortest`.
The sprint-022 entry below shows the plain forms it printed then.

The `--help` of `runcoach state` says that a race's age is counted to the second, so a race leaves
the 1095-day window at the time of day it started: with no `--as-of`, a race on its last day can be
in this morning and out this evening.

`PATCH /me` refuses a `display_name` holding a lone surrogate (a `\ud800` escape in the JSON, which
is not text) with a 422 naming `display_name`, and nothing is written; it was a 500.

### Migration required

None for the store: the API creates the `goals` table on its first start. `contracts/openapi.yaml`
bumps `info.version` to `0.6.0-draft`. One bump covers two changes a generated client sees as
breaking: the sprint-022 `Determinant` `oneOf` (each `determinants[]` entry changed type for a
client generated from `0.5.0-draft`, which the entry below called additive) and the goal contract
(`GET /goal`, `PUT /goal` and `POST /goal/preview` are `implemented`; `GoalContract.status` loses
`superseded`, which is never served; `GoalRace` loses the planned `course_elevation` and
`environment` objects, which the input accepts only as null; `PaceTarget` gains its fields, every
one required: `as_of`, `timezone`, `race`, `provenance`, `assumptions` and `parameters` are never
null, the projection's figures, `projected_time_s` and `avg_pace_s_per_km` among them, become
nullable, and `gap_to_goal` (a `GapToGoal` before) and `effort_note` (a nullable string before)
narrow to null only, a non-null value refused; each `GoalLeaveOneOut` row carries a required boolean
`sets_the_line`, and `GoalConfidence.reasons` can hold `one_race_sets_the_line`). A client generated from `0.5.0-draft` regenerates. The CLI and API are released together.

## 2026-10-26 through 2026-10-28 — Sprint 022: The endurance exponent b from tagged races

### The endurance exponent b from tagged races: `GET /state` and `runcoach state`

F029: the system serves its second owned fitness estimate, the individual endurance exponent b, the
`b` of the Riegel model `T2 = T1 · (D2 / D1)^b` that projects a time at one distance to another. It
is fitted from the races the athlete marks Race in Garmin Connect, beside threshold pace, with the
constants the user ruled on 2026-10-23 and 2026-10-24 (spec/04 section 4.3.5, `research/00` REG-32).
The Race tag is the only signal: nothing judges from pace or heart rate whether a race was run
all-out (user ruling 2026-10-26; IDEA-199 holds a shared heart-rate check).

**Which races count.** Every running session tagged `race` at or before `as_of` is listed, used or
excluded with its reason, checked in this order: a race whose workout name is listed in
`threshold_workout_names` is read as a threshold workout (`admitted_as_workout`); a race 1095 days
old or more is `outside_window`; one with no usable duration is `duration_unavailable` (or
`summary_unreadable`); stored flags that do not decode are `quality_flags_unreadable`, and a stored `distance_regressed` or `smart_recording` flag excludes it before any
record is read; then the fitness screen (`fitness_dropped`); then F013's flags from the records
(`distance_regressed`, `smart_recording`, `grade_clamped`; `features_unavailable` when they do not
compute); then a GAP pace that is missing, zero or not finite (`gap_pace_unavailable`). Degraded GPS
excludes no race, and a race with no altitude counts at its flat pace.

**The fit.** Each race enters by its GAP-equivalent distance, `D_eq = 1000 × time / GAP pace`
metres: the flat distance its grade-adjusted pace covers in its time. On a hilly course `D_eq` reads
longer than the distance run, because grade-adjusted pace counts the climbing: the corpus's hilly 8
km real run (`hilly_run_8k_fr945`) reads 8,801 m against 8,348 m run, 5.4 % longer. b is the
weighted least-squares slope of log time on log `D_eq`; a race weighs 1 until it is 913 days old and
its weight then falls to 0 at 1095 days, so a race fading out of the window moves b gradually rather
than in a step while the races still count three or more and the others still span twofold; a race
that alone gives the twofold spread still leaves in a step at 1095 days, when b turns to the
population value. Its interval still widens in a step each time a fade takes the count below a
whole number of races. b is individual only when the races used count at least three and the longest
`D_eq` is at least twice the shortest. A fading race counts by its weight: the count is the
effective number of races, (sum of weights)^2 / (sum of squared weights), which is the number of
races while every weight is 1, and the same count sets the error (the weighted standard error over
that count less 2) and the 80 % interval's Student's t (the whole part of the count less 2 degrees
of freedom, the count read with a 1e-9 slack so that equal weights an ulp short still count whole;
z past 30). So with three races b is the population value as soon as one of them starts to fade;
with more, the error moves toward that of the fit without the fading race. Its label is `high`
while the error is at most 0.02, `medium` to 0.04 and
`low` above; it reads the error alone, and the interval, t included, carries the precision, so with
few races compare fits by the interval. Below that bar the population default stands: b 1.06, error 0.05, a z interval of 0.996
to 1.124, `low`, provisional, with the races still listed. A fitted b under 1 is served with
`below_one` true, a warning that outranks the label and changes nothing else. Nothing is stored: b
is recomputed on every read, so a race untagged in Connect drops out at the next read.

**The fitness screen.** A race is left out, `fitness_dropped`, when the athlete's fitness (the load
chart's CTL) on the day before the race had fallen more than 30 % from its value four weeks earlier
(29 days before the race). The day before is read so that the race's own load does not count. On the
athlete's store, measured at planning on 2026-10-24 before any race was tagged: the 2025-11-02
marathon, run after an injured month, fell 40 % (47.9 to 28.9) and is left out once tagged; the other
race-shaped runs measured, from 2023-10-08 to 2025-06-07, fell 1 to 24 %. A day before the chart's first day gives a null
figure and the race passes.

**`GET /state`.** `determinants` gains a second entry after `functional_threshold_pace`:
`riegel_exponent`, with `estimate` (`value` b, `unit` `1`, its interval and label, `provisional` for
the population value), `unavailable` (`estimate_not_finite` when a race's figures overflow; the races
are still listed), `trend` (`unknown`), `error`, `t_multiplier`, `population_default`, `below_one`,
`efforts` (each race used with its time, distance, GAP pace, `gap_equivalent_m`, weight, the two
fitness figures and their drop, the day-before day's `provisional` and `after_gap`, and its residual
against the line, null below the bar), `excluded` (with the three fitness figures for
`fitness_dropped`) and `parameters`, the constants. The threshold entry is unchanged; its `excluded`
lists, as before, each tagged race outside 20 to 60 minutes as `outside_threshold_band`.

**`runcoach state`.** After the threshold lines it prints the b block, in this form (the figures are
illustrative):

    Endurance exponent b 1.060 (80 %: 1.035 to 1.084), high, from 8 races in the last 1095 days, 5.0 to 42.5 km
    Race in b 2024-05-05: 5.0 km (5.0 km adjusted), 0:20:00, fitness 36, fell 3 % over 4 weeks, weight 1.00, +0.4 % against the line
    Race left out of b 2025-11-02: fitness fell 40 % over 4 weeks (48 to 29)

The fitness change reads `rose 5 % over 4 weeks`, `fell 42 % over 4 weeks` or `no change over 4
weeks`, and `fitness 29 (-)` when the earlier figure is missing. The weight prints to two decimals,
or, when it is under 1 but would print as 1.00, with the fewest decimals, up to 6, that show it
under 1 (`weight 0.999`, `weight 0.99996`), so a fading race never reads `weight 1.00`. While a race used is fading, the fitted first line
gives the races counted by their weight after the window, cut to one decimal (`from 4 races in the
last 1095 days, 3.7 counting the fade, 5.0 to 42.2 km`). Below the
bar the first line reads `Endurance exponent b 1.06 (population default, 80 %: 0.996 to 1.124), low:
2 races in the last 1095 days; 3 are needed`, `... low: 3 races in the last 1095 days, 2.7 counting
the fade; 3 are needed` when a fading race is what leaves the count short, or `... low: 4 races
in the last 1095 days, too close in distance; the longest must be at least twice the shortest` when
the races clear the count but the longest is under twice the shortest (four 5Ks, or five 5Ks and an
8K), with `, N excluded by the fitness screen` when any were, followed by `Mark a race as Race in
Garmin Connect and run runcoach sync tags --since <its date>`. A race left out because it is too old reads `1095 days or more before <as_of
date>`. A fitted b under 1 adds `b reads below 1: a race used was probably not all-out, or a trail
race; check the races listed`. The b block's race lines read `Race in b` and `Race left out of b`,
and the threshold block keeps `Race used` and `Race excluded`, so a race in both blocks is not
listed twice under one label. Against an API from before this release the block is one line,
`Endurance exponent: not served by this API; update it and restart`, and the command exits 0.
`--as-of` passes through.

**Tagging your races.** Mark each race as Race in Garmin Connect, then run `runcoach sync tags
--since <its date>`; to tag races already in the store, `runcoach sync tags --since 2023-01-01`
reaches every race the 1095-day window can use today. A tagged race lasting 20 to 60 minutes also
enters threshold pace: on the athlete's store, the five 5Ks of 2024 and 2025 (20:06 to 20:33) will,
once tagged.

### Changed

`GET /state` now builds the load chart on every request, tagged races or none, for the fitness
screen. A store whose chart cannot be built is a 500 with the chart's message, and threshold pace
is withheld too: any session with no saved load row, whatever its sport, is a 500 whether or not any race is
tagged, and so is a stored `start_time` that is empty, naive or does not parse on any session.
Before this release `GET /state` read only the tagged races and the threshold workouts. `GET
/metrics/load` answers such a store with the same 500 and the same message.

F028 follow-up: an archive import's cost for a night that replaces nothing no longer grows with the
nights already stored. A night that replaces an earlier summary of itself still costs more as the
store's RR intervals and sidecar rows grow, since deleting the earlier summary's rows scans those
two tables: they have no index on the session, and none is added here, since it would be built on
the athlete's store at the next start.
The night path checks the schema at a job's first night only, where it checked before every night (each activity's ingest still checks it), and the reads made for each night
look up indexes instead of scanning every session; a night's load is dated in the time zone the job
captured when it started, so a config change during the job no longer moves it. What an import
stores and reports is unchanged. The first time the API starts after upgrading, it creates these
indexes on the sessions table (`CREATE INDEX IF NOT EXISTS`): `sessions_upload_order`,
`sessions_series_start` (on the source device, the summary's `series_start` and the start time),
and `sessions_latest_sex`, `sessions_latest_body_mass_kg`, `sessions_latest_height_cm`,
`sessions_latest_resting_hr_bpm`, `sessions_latest_max_hr_bpm` and
`sessions_latest_threshold_hr_bpm`. No stored row changes. `sessions_series_start` reads each
session's `series_start` only from a summary that is valid JSON, so it builds whatever a stored
summary holds, and a summary that is not JSON can still be written.

### Migration required

None for the store or the config. `contracts/openapi.yaml` keeps `info.version` `0.5.0-draft`: the
change is additive. `Determinant` becomes a `oneOf` discriminated on `name`, of
`ThresholdDeterminant` (the threshold schema, its `name` enum narrowed to
`functional_threshold_pace`, the one name it serves, so a generated client can narrow on `name`)
and the new `RiegelDeterminant` (with `RiegelEffort`, `RiegelExclusion` and
`RiegelExponentParameters`), and `getState` documents its 500.
A client that reads `determinants` as a list of threshold entries must read the `name` first, since
the list now holds two. An older `runcoach state` prints the threshold lines as before and ignores the
new entry; the updated one prints the line above against an older API.

## 2026-10-21 through 2026-10-22 — Sprint 021: Overnight HRV from the watch's HRV_STATUS files

### Overnight HRV from the watch's HRV_STATUS files

F028: the watch writes one HRV_STATUS file (FIT `file_id.type` 68) for each night, and the API now
stores the night it holds as the trend's overnight tier (`hrv_source_tier` `health_api_overnight`).
The file needs no Developer Program: it arrives by the two routes that already reached the API, the
per-day zip `runcoach sync` downloads for Health Snapshots and the account export's uploaded-files
archives that `runcoach import` reads. Both counted it as a non-activity file of type `68` before.
The tier's rank is unchanged (strap, then Health Snapshot, then overnight), so a Health Snapshot
dataset that selection can use still outranks the nights. Because the watch records a night almost
every day, a Health Snapshot layoff of more than 21 days no longer reports a `coverage_gap` once
nights are stored; the snapshot dataset's band and n are unchanged.

**The stored night.** One `sessions` row per night: sport `other`, `activity_tag` `overnight_hrv`,
name "Overnight HRV", `hr_source` `wrist_ppg`, `rr_source` `overnight_ppg`, `quality_flags` empty,
starting at the summary's timestamp (near the wake time, not the sleep start). Its rMSSD
(`rmssd_precomputed` and `resting_rmssd_ms`) is the file's `last_night_average` as Garmin computed
it. The `summary` holds `duration_s`, `series_start`, `last_night_5_min_high`, `hrv_values` and
`hrv_values_valid`; `duration_s` is the span of the 5-minute series, from its first value to its
last (0 with no series), not the sleep time. Its source reads as the watch followed by
`hrv_status` (`fr945_lte fw17.4 hrv_status`), because on a morning with a Health Snapshot the watch
often writes the night's summary in the same second the recording starts, or one second before it
(of the 27 wrist Health Snapshots from 2026-08-28 to 2026-10-20, 8 started in the night's second
and 9 one second after it; on the other snapshots the summary came earlier, on 2026-10-12 by 98
minutes), and the label keeps the two from sharing one id, so both are stored. The 5-minute values are stored in the new table
`overnight_hrv_values`, which no route serves; Garmin's status, weekly average and baseline bounds
go to the quarantine sidecar and decide nothing. A plain upload of an HRV_STATUS file, with or
without `runs_and_captures_only`, takes this path (before this release, a plain upload was a 400
and an upload with the switch a 200 `non_activity` skip); with `resting_capture` it is a 422.

**No night.** A file whose summary has no `last_night_average`, or one that is 0, negative or not
finite, or that has no summary at all, stores nothing: `POST /sessions` answers 200 `IngestSkipped`
with `reason` `no_night` and `file_type` `hrv_status`, and the import's row is `no_night`. Such a
file is counted, is not a failure, and later default syncs do not start from that day. Measured on
the account export: 46 of its 1,409 HRV_STATUS files hold no night, 41 of them written just after
midnight before the same day's morning file.

**The later summary wins.** When the watch summarises one night twice (the same device and the same
first value timestamp, `summary.series_start`), the file with the later summary timestamp replaces
the stored night, its values and its sidecar rows in one transaction, whatever its value count. The
new night's id is derived from its own timestamp, and the 201 carries `replaced_session_id`, the id
it replaced. An earlier summary of a stored night is a 409 naming the stored night, as the same file
uploaded again is. Measured on the account export: 2 nights are summarised twice, 2023-04-08 and
2024-01-01; on 2024-01-01 the later file holds 104 values against the earlier one's 106, and it is
the one kept.

**Listing.** `GET /sessions` leaves nights out unless the new query parameter `include_nights` is
true (default false); `runcoach sessions --nights` lists them, each named "Overnight HRV". In
`GET /metrics/load` a night appears under its day's `excluded` with reason `sport_not_running`;
the day's load and `/state` are unchanged (checked for 2026-10-10 on a copy of the athlete's store).

**`runcoach ingest`.** A file that stores nothing prints `Skipped: no_night` (exit 0); a night that
replaced one prints `Ingested as session <new> (quality flags: none); replaces <old>`.

**`runcoach import` and `runcoach import-status`.** The report reads:

    Stored: N runs, M resting captures, K nights
    Replaced: N (night summaries replaced by a later summary of the same night, not extra nights)
    No night: N
    Already stored: N

`, K nights` is left out when K is 0, `Replaced:` and `No night:` print only when non-zero, and an
API that serves no file rows gives a first line of `Stored: N`. Nights count in the job's total and
its progress, so against this API the progress lines read `Status: running (N activities and
nights)` and `Processed X of N activities and nights`; against an older API they stay `Status:
running (N activities)` and `Processed X of N`.

**`runcoach sync`.** A night in a day's zip is counted on the `Stored:` line (a replacement too) and
a repeated one on `Already stored:`. The summary gains the line `No night: N` between `Not an
activity: N` and `No FIT file: N`, printed on every run, 0 included. The range walk asks for nights
(`include_nights=true`), so a store whose newest row is a night starts the range the day before that
night. Before the first upload the sync reads the served contract, and an API whose `IngestSkipped`
reasons lack `no_night` stops it, with nothing uploaded:

    Error: the API does not store overnight HRV (no_night): update it and restart the API

A 201 or 200 reply without `filter_applied` (an API restarted on an older build during the sync)
still stops the sync, and the stop now names an item already stored without the rule:

    Error: the API does not support runs_and_captures_only: update it; <item> was already stored as session <id> without the rule
    Error: the API does not support runs_and_captures_only: update it; <item> was already stored without the rule
    Error: the API does not support runs_and_captures_only: update it

The second form is a 201 that names no session, the third a 200.

**Loading the nights already on disk.** First check that `~/.runcoach/api.toml` holds
`threshold_workout_names` (required since the F027 release, `[]` allowed): without it the updated
API stops at start. With the updated API and CLI running, run `runcoach import`
on the account export already imported once (its runs and captures read `Already stored`), then
`runcoach sync --since 2026-10-09` for the days after the export was made. Measured on the account
export (exported 2026-10-10) at sprint planning, the import should report 1,361 nights stored, 2
replaced, 46 no night and 43,797 non-activity files, the report lines reading `, 1361 nights` at the
end of `Stored:`, `Replaced: 2`, `No night: 46` and `Non-activity files: 43797`. The release demo
re-measured these on a copy of the store and the counts held. The import took 1:02 (1:01:52 by the
CLI; 1:02:04 on the demo's first run), against 0:21 for the earlier import of the same export, which
held no nights. The pace drops from the first HRV_STATUS file on: about 25-50 s per 100 activity
files before it, against 86-179 s per 100 in the spans holding nights. The cause is not yet
measured.

**Measured comparison (the premise of IDEA-180).** Measured on the account export, 2026-10-20, and
re-measured at sprint planning and by the release demo, each figure with its method: the overnight
nights cover 1,358 local days from 2023-01-17 to 2026-10-10 (1,361 rows). Taking the earliest night
on each local day, their ln rMSSD sd is 0.18 (0.12 over the 71 days since 2026-08-01), and their
median night-to-night change in ln is 0.11 under every pairing the demo tried. The snapshot spreads
are over all readings: an ln sd of 0.42 (0.30 from 2026-10-01) for the 26 wrist Health Snapshots
from 2026-08-28 to 2026-10-18 and 0.53 for the 13 strap snapshots. Their night-to-night change, 0.32 for the wrist and 0.35 for the
strap, pairs each reading with the next one only when the next falls on the consecutive calendar
day. On days holding both, pairing the earliest reading on each side of the same local day, the
night against the wrist snapshot reads r = -0.06 (19 days) and against the strap snapshot r = 0.60
(8 days). IDEA-180 holds these figures
for a re-rank of the tiers; this release does not change the rank.

**Correction to the sprint-017 entry: the daily Task Scheduler line.** That entry stands as
released. Its command leaves the log path unquoted, which breaks for a profile path holding a space.
The quoted form depends on the shell. From PowerShell 7.3 or later:

    schtasks /Create /SC DAILY /ST 07:00 /TN "runcoach sync" /TR 'cmd /c runcoach sync >> "%USERPROFILE%\.runcoach\sync.log" 2>&1'

From a Command Prompt (cmd.exe):

    schtasks /Create /SC DAILY /ST 07:00 /TN "runcoach sync" /TR "cmd /c runcoach sync >> \"%USERPROFILE%\.runcoach\sync.log\" 2>&1"

Each passes `/TR` as one argument with the log path quoted (checked by echoing the arguments in place
of `schtasks`). Do not give the cmd.exe line to PowerShell: PowerShell does not read `\"` as an
escape and splits `/TR` in two. Windows PowerShell 5.1, and PowerShell 7.0 to 7.2, drop the inner
quotes of the PowerShell line. From those, open a Command Prompt (`cmd`) and run the Command Prompt
line there. In the PowerShell line `%USERPROFILE%` stays as written and
the task's `cmd /c` expands it when it runs; cmd.exe expands it when the task is created. Add `/F` to
replace a task of that name. A task created this way runs only while the user is
logged on; a day missed while logged off is fetched by the next run, whose range reaches back to the
last completed sync.

### Migration required

`contracts/openapi.yaml` `info.version` is now `0.5.0-draft` (was `0.4.0-draft`): `POST /sessions`
stores the watch's overnight HRV_STATUS files, its 200 skip reply gains the reason `no_night` (a file
with no night), `filter_applied` on that reply is now true or false where it was always true, and a
200 can now come back without `runs_and_captures_only`. Update the CLI with the API. Against the new
API an older CLI's `runcoach sync` reports an HRV_STATUS file with no night as `Failed` ("API returned
200 with an unknown skip reason 'no_night'") and goes on with the sync, but exits 1, and because it
counts the failure as temporary, every later `runcoach sync` without `--since` reaches back to that
day ("Starting at ...: a failed item on that day") and fails on the same file again. An older CLI's
`runcoach ingest` of an HRV_STATUS file with no night ends in a `KeyError: 'session_id'` traceback
(the API now answers it 200 `no_night`, a reply that CLI does not read); nothing is stored.

The other changes are additive. `GET /imports/{import_id}`
(and the `POST /imports` reply) gains the file-row outcomes `replaced` and `no_night`; every
import's `counts`, on `GET /imports` too, gains the keys `no_night` and `replaced` (default 0, so a
job stored before them still serves); `GET /sessions` gains `include_nights`; and a `POST /sessions`
201 can carry `replaced_session_id`. An older CLI's `runcoach import` counts stored nights as runs
and leaves replaced and no-night files out of its report, and the updated `runcoach sync` reads the
served contract before its first upload and stops against an API that lacks `no_night`, with nothing
uploaded. So update the API and the CLI together.

Deleting a night that holds 5-minute values needs the updated API. An API older than this release
cannot delete such a night: its `_child_tables()` does not know the `overnight_hrv_values` table
that holds the values, so the delete fails on the foreign key. A night with no 5-minute values
has no rows there, and an older API deletes it. So update the API before deleting a night.

## 2026-10-19 through 2026-10-20 — Sprint 020: Threshold pace from sustained work reps, by tag or workout name

### Threshold pace from sustained work reps, by tag or workout name

F027 fixes the sprint-019 known issue below (that paragraph is a record and stands). Its advice to
remove the Training tag from a workout of several reps shown `in 1 block` is superseded for reps
under 4:50: leave the tag on such a workout; recovery jogs written as open-target steps are no longer
read, and `runcoach state` now says why a workout was left out. Longer speed reps are counted (see
the known issue at the end of this entry), so tag Training only sessions meant as threshold work.

**Admission.** A running session is a threshold workout when its `activity_tag` is
`threshold_workout` (Training in Garmin Connect, as before), or when its laps have been read and one
of its workout steps carries a workout name listed in the API's new config key
`threshold_workout_names` (compared stripped and case-insensitively; the session's tag may be null,
`race` or `threshold_workout`). A listed name beats a Race tag: such a session is read once, as a
workout, and leaves the races. A race-tagged session whose laps were never read, or whose lap or step
read fails, cannot be name-checked and stays a race. A session with any other tag is never admitted by
name. An untagged session whose lap or step read raises is logged at ERROR with its session id and
is silently not a workout (it appears in neither `efforts` nor `excluded`); a race-tagged one is
logged the same way and stays a race; a Training-tagged one is excluded as `laps_unreadable`, as
before.

**Which laps count.** Only work reps. A work lap is a lap of intensity `active` or `interval` under a
workout step of intensity `active` or `interval` that is not a repeat step and whose target is
neither null nor open; a rep is a run of adjacent work laps under one step, its length their summed
timer time. A rep
of at least 290 s (`workout_min_rep_s`: 5 minutes with 10 s of grace) is sustained, and a workout with
no sustained rep is excluded as the new reason `no_sustained_work`. A sustained rep counts when its
grade-adjusted pace is within 10 % of the fastest sustained rep's (`workout_rep_band` 1.10; the
fastest always counts), and the counted reps must total at least 590 s (`workout_min_active_s`, was
600; no maximum), else `active_time_below_minimum`. The counted time is now decided after the record
read and the quality flags, so a short workout recorded in smart mode reads `smart_recording` where it
read `active_time_below_minimum`. Warm-ups, cool-downs, recovery steps and reps under 4:50 never
enter the estimate. A work lap with its end equal to its start and under 2 s of timer time (a
remainder lap) adds its time to its rep; any other work lap whose times do not read excludes the
workout as `lap_times_unreadable`, and a cool-down lap with bad times changes nothing. On the
athlete's runs since September: each Progression Run reads its 10-minute fast finish (and the 5-minute
step after it when the pace is within 10 %) and drops its 20 to 60 minute easy opening; each Goal Pace
Run reads both work steps, as before; the Training-tagged Speed Repeats of 2026-10-07 reads
`no_sustained_work`, its 800 m reps being under 4:50; the Speed Repeats of 2026-10-16 carries no tag
and its name is not listed, so it is not a workout at all and appears nowhere in `GET /state`.

**`GET /state`.** Each workout effort and exclusion carries `admitted_by` (`["tag"]`, `["name"]` or
`["tag", "name"]`; null on a race) and `workout_name` (the stored name on its first step row that has
one, else null); `excluded` gains `no_sustained_work`; a workout's `duration_s` is the counted reps'
time and `active_blocks` the runs of consecutive counted laps; `parameters` gains `workout_min_rep_s`
(290) and `workout_rep_band` (1.10) and serves `workout_min_active_s` 590. The effort and exclusion
descriptions name the counted reps. `contracts/openapi.yaml` `info.version` is `0.4.0-draft` (new
fields and a new enum value, all additive). The pydantic `SessionLap` and `SessionWorkoutStep` models,
which no route served, are removed from the API package; the contract components of those names stay.

**`runcoach state`.** Workout lines used and excluded carry the admission after the date: `(tag)`,
`(name Progression Run)` or `(tag, name Goal Pace Run)`. `no_sustained_work` reads "no work rep of
4:50 or longer", `active_time_below_minimum` now reads "under 9:50 of counted work reps" (the reps
within 10 % of the fastest) and `no_workout_steps` "no lap of a work step". The unavailable message
names the `threshold_workout_names` list beside the Training tag, and the API restart a changed list
needs (the API reads its config once, at startup). The help text states the rule in one paragraph
(a work step with a target, held for at least 4:50, within 10 % of the workout's fastest such rep,
summing to at least 9:50); those three figures are typed into the help and are not tied to the
served parameters by a test. The workout name, an unknown reason or unavailable value, and a non-200
body (cut to 200 characters) print each control character as `?`, as every other command prints
Garmin text, so a name cannot start a second line or send an escape sequence to the terminal.

**Stored laps and steps.** `laps (session_id, lap_index)` and `workout_steps (session_id, seq)` are
unique indexes. A store holding a duplicated lap or step row refuses to start, naming the table and
the session ids, before anything is written; a duplicate can only come from a write outside the API,
and the release gate runs the duplicate query on a copy of the store before the first start. To
recover, delete the duplicated rows the message names and start the API again.

**Heart-rate source.** An out-of-range heart rate (an integer beyond the store's 64-bit range, from a
field a writer declared 64-bit) is no longer a present heart rate when `hr_source` is inferred: a
connected strap whose records hold only such values does not read `chest_strap`.

**Known issue: reps faster than threshold count.** Neither a rep's length nor the band tells
threshold from faster work. A Progression Run's finish step, targeted at 3:53-4:05/km, counts: on
2026-09-05 and 2026-09-23 it is the only counted rep. A Training-tagged session of 6 x 1600 m (reps of
374-406 s) would count every rep. The athlete ruled both faster than threshold (2026-10-20); IDEA-177
owns the rule. Until then, do not tag mile repeats Training; taking `Progression Run` off the list
also drops its Goal Pace middle step.

### Migration required

`api.toml` requires `threshold_workout_names`, with no default: an API started without it stops with
a help entry naming the field and an example. For admission by tag only, as before, add the line

    threshold_workout_names = []

The athlete's list (2026-10-18):

    threshold_workout_names = ["Goal Pace Run", "Threshold", "Tempo", "HR Tempo", "Steady State", "Goal Pace Long Run", "Progression Run"]

The env form is `RUNCOACH_THRESHOLD_WORKOUT_NAMES='["Threshold"]'` (JSON). `runcoach-api init`
writes `threshold_workout_names = []` and takes a repeatable `--threshold-workout NAME`. Rollback
warning: the config forbids unknown keys (`extra="forbid"`), so an older API refuses an `api.toml`
that holds the key; rolling back means removing the line.

Then run `runcoach sync laps --since 2026-08-01` so the recent workouts carry their steps: a workout
admitted by its name needs read laps, and one admitted by its tag is `laps_not_read` until then. On
the athlete's store (2026-10-19, a copy) that command attached 41 runs and ended with exit 1 naming
the one 2026-09-01 session whose stored id is a random UUID (IDEA-171); the laps it attached stand. An
earlier `--since` also works, at one Connect download per run not yet read; reading laps from the
export zip instead is IDEA-175.

## 2026-10-16 through 2026-10-17 — Sprint 019: Laps, workout steps and threshold pace from workouts

### Laps and workout steps from the FIT file

F025: every upload stores the file's laps and workout steps with the session, in the same
transaction, on every path (`POST /sessions`, `runcoach import`, `runcoach sync`): table `laps`, one
row per `lap` message in file order (start and end as signed seconds from the session start, timer
and elapsed time, distance, intensity, workout step index, lap trigger), and table `workout_steps`,
one row per `workout_step` message in file order (message index, the workout's name, step name,
intensity, duration type and value, target type, value and range), all as fitdecode resolves them and
not converted (spec/02 section 2.3.2). A FIT invalid value, an enum fitdecode cannot name and a
negative or non-finite duration or distance are stored as null. With two or more `session` messages
only the laps that start inside the first session are stored. The new column `sessions.laps_read_at`
is the UTC instant the session's laps were last read from a file; null means never read, not "no
laps", since a file with no lap and no workout step sets it with zero rows. `GET /sessions/{session_id}`
serves `laps`, `workout_steps` (file order) and `laps_read_at`. Deleting a session deletes its laps
and steps.

Any integer a file carries beyond the store's signed 64-bit range (a field the writer declared
64-bit) is now stored as null, in a lap, a workout step, a record, the strap serial, the profile and
zone values and the device rMSSD; such a file got a 500 before and is now stored with 201.

`PUT /sessions/{session_id}/laps` (operation `attachSessionLaps`) reads a stored session's laps and
workout steps from its original file, multipart `file`, under `POST /sessions`'s size limit. An
unknown session is a 404 before the file is read; a file `POST /sessions` refuses gets its 400 or 413
and detail; a file whose session id (derived from its device and start) is another session's is a 409
naming both ids and both start instants. Each writes nothing. Otherwise, in one `BEGIN IMMEDIATE`
transaction, it replaces the session's `laps` and `workout_steps` rows and sets `laps_read_at`,
writing no other table or column, and answers 200 `{session_id, laps, workout_steps}` with the row
counts; repeating the call leaves the same rows.

`POST /laps/candidates` (operation `matchLapCandidates`) is read-only: it takes 1 to 500 items, each
`connect_activity_id` (once per request) and `start_time` (UTC to the whole second, ending `Z` or
`+00:00`, as `PUT /race-tags` takes it; anything else is a 422), and answers each item, in request
order, `matched` (exactly one stored running session starts on that second, resting captures
excluded), `not_stored` or `ambiguous`, with the matched session's `session_id` and `laps_read_at`.
Distance and duration are not compared: the attach endpoint's identity check proves the match.

`runcoach sync laps --since YYYY-MM-DD [--until YYYY-MM-DD]` (`--until` defaults to today) attaches
laps to stored runs from their Garmin Connect originals. It first checks that the API's
`/openapi.json` lists both operations ("the API does not support sync laps: update it and restart the
API" when not), then lists the range's activities as `runcoach sync` does, sends each running-family
or `other` activity that is not manual to `POST /laps/candidates` in batches of 500, and for each
matched run whose `laps_read_at` is null downloads the original and sends its one FIT entry to `PUT
/sessions/{session_id}/laps`. A run already read is not downloaded; a download that does not hold
exactly one FIT entry is failed (`zip_entries`). It prints `Laps: attached N, already read N, not
stored N, ambiguous N, identity mismatch N, no FIT original N, failed N`, then one line per identity
mismatch and per failed item, and exits 1 when any item failed or mismatched or the run stopped. A
stop (a login needed, a Garmin rate limit or no reply, an error on the listing, a web page for a
download, the API unreachable or answering the candidates other than as above) prints its message,
worded as `runcoach sync` words it, with `runcoach sync laps --since <day>` as the retry command
where the message gives one, after the report so far when the stop comes once the runs are planned
(a stop at the API check, on opening Garmin or on the listing prints no counts). It
never reads or writes `sync-state.json` and never writes a race tag. `runcoach sync --since X laps` is
a usage error naming `sync laps --since`.

Migration: existing runs stored before this release have no laps until `runcoach sync laps --since
2016-01-01` reads them (once, with the API and the Garmin login in place); a new upload stores its
laps itself. A stored run whose id is not the device-and-start id cannot have laps attached: the
attach answers 409, and `runcoach sync laps` reports it as an identity mismatch and exits 1 for any
range covering it. One such run is known, on 2026-09-01 (IDEA-171).

### Threshold pace from threshold workouts tagged Training

F026 fixes the threshold workout read as a race. This entry supersedes the sprint-018 known-issue
paragraph (a race entered at its whole activity's GAP pace and timer duration, so the 2026-09-30
activity, a threshold workout tagged Race, entered at 5:02/km and the estimate read 5:01/km); that
paragraph is kept as released. Races are unchanged and still read whole. A threshold workout is now
tagged Training in Garmin Connect and read over the laps the watch marks active under workout steps it
marks active, so its warm-up, its cool-down and any recovery the watch marks rest or recovery are left
out, while a recovery written as an active step (an open jog step, as some interval workouts write
them) is counted.

To apply it to workouts already stored: retag each threshold workout's event type as Training in
Connect, then run `runcoach sync tags --since <day>` (a stored `race` becomes `threshold_workout`,
counted `retagged`) and `runcoach sync laps --since <day>` (a workout is read from its laps, and one
whose laps were never read is excluded as `laps_not_read`).

Tags: `runcoach sync tags` and the tags step of `runcoach sync` send Connect's event type `typeKey`
`training` (exact case; observed on live summaries 2026-10-16, not in Garmin's documentation) as the
tag `threshold_workout`, `race` as `race`, and any other as null, in the item's new `tag` field. Before
sending they check that the served `/openapi.json` lists `tag` on the item schema; an API without it
is sent nothing ("the API is too old for workout tags: update it and restart the API"), exit 1. The
counts line is now `Race tags: tagged N, retagged N, cleared N, unchanged N, not stored N, mismatch N,
ambiguous N, other tag N, skipped N, workouts tagged N`, `workouts tagged` counting the items whose
stored tag became `threshold_workout` (tagged or retagged), and a workout not stored, mismatched or
ambiguous gets its own line (`Workout not stored: ...`, `Workout mismatch: ...`, `Workout ambiguous:
...`) as a race does. `PUT /race-tags` items take exactly one of `tag` (`race`, `threshold_workout`
or null to clear) and the older `race` (true for `race`, false for null); both, or neither, is a 422,
as is an explicit `race` null. On the matched run the stored and the wanted tag decide: null to a
tag is `tagged`, a tag to null `cleared`, `race` to `threshold_workout` or back the new outcome
`retagged`, an equal tag `unchanged`, any other stored tag `other_tag`; `tagged`, `cleared` and
`retagged` are written. The counts gain `retagged` and `by_tag` (per tag, its `tagged`, `cleared` and
`retagged`; `cleared` keyed by the stored tag). Resting-capture tags are never touched.

`GET /state`: a running session tagged `threshold_workout` qualifies when, in this order, its laps
were read (else `laps_not_read`), no active lap (intensity `active`, its workout step index naming an
`active` step) has a null start, end or timer time or ends at or before its start (else
`lap_times_unreadable`), it has an active lap (else `no_workout_steps`), the active laps' timer times
total at least 600 s, with no maximum (else `active_time_below_minimum`), it carries neither
`distance_regressed` nor `smart_recording`, and its active GAP pace, F013's counted segments that start
inside an active lap's `[start_t, end_t)` window, is finite and above zero. A read of its stored laps or
steps that fails excludes it as `laps_unreadable` (logged), and `quality_flags_unreadable` and `features_unavailable`
apply as for a race. A workout enters the same filter as a race, with the same 2.5 % typical error,
at its session start. Each effort and exclusion carries `kind` (`race` or `threshold_workout`); a
workout's `duration_s` is its active time, its `gap_coverage` and `gps_degraded_fraction` are over
its active windows, and it carries `active_blocks`, the runs of consecutive active laps (null for a
race). `parameters` gains `workout_min_active_s` (600). `short_races_only` now reads races only: it is
true when at least one race is used and every race used lasted under 1800 s, and a history of
workouts alone reads false (sprint-018's flag read "every effort used").

`runcoach state` heads `Threshold pace 4:22/km (80 %: 4:15-4:30), high, from 2 races and 1 workout,
the last on 2026-09-30`, leaving out a zero part (`from 1 workout`, `from 2 races`), prints one line
per workout used (`Workout used 2026-09-30: 0:27:10 active in 1 block, GAP 4:26/km, gain 0.98,
degraded GPS 0.0 %, weight 98 %`) and per workout excluded (`Workout excluded <date>: <reason in
words>`, for example "its laps have not been read: run runcoach sync laps --since <date>"), and ends
each race and workout line used with `, weight N %`, its share of today's estimate, computed from the
served gains. A race or workout recorded with the `smart_recording` flag is excluded as "recorded in
smart or irregular recording mode": the stored flag covers both recording modes. With no qualifying
effort it prints `Threshold pace unavailable: no tagged race of 20 to 60 minutes and no threshold
workout with 10 minutes of active laps.`, then how to mark a race as Race or a workout as Training and
the `runcoach sync tags` and `runcoach sync laps` commands to run. Its help text says each effort used
shows its weight and that the 80 % interval covers race-to-race scatter, not a biased input: a race or
workout read wrongly moves the estimate and the interval together.

Known issue: a Training tag alone does not make a workout threshold work. A workout whose watch writes
its recoveries as active steps (an interval session such as 8x800 m with open 400 m jogs) is read with
its jogs, slower than the pace of its reps. On the athlete's store one such session, the 2026-10-07
Speed Repeats, was read as 16 laps at 4:52/km in one block and moved the estimate from 4:28/km to
4:41/km (runs since 2026-09-01). Until this is fixed, read each workout's line in `runcoach state`: a
workout of several reps shown `in 1 block` was read with its jogs, so remove its Training tag in
Connect. A workout whose watch writes its recoveries as rest or recovery steps reads one block per
rep and is read as intended. Telling a threshold workout from other training is IDEA-170.

### Migration required

`contracts/openapi.yaml` `info.version` is now `0.3.0-draft` (was `0.2.0-draft`): the responses gain
enum values an older client does not know (the outcome `retagged`, the exclusion reasons above,
`kind` `threshold_workout`). Update the CLI with the API. Against the new API an older CLI's `runcoach
sync tags` stops on the first batch that answers `retagged` (the answer cannot be understood), and,
because it sends `race` true or false for every listed run, it silently clears a stored
`threshold_workout` tag: a run Connect marks Training is sent `race` false, the outcome is `cleared`,
and nothing stops. An older `runcoach state` prints a workout used as `Race used` and the new
exclusion reasons as served.

### Changed

- F022/F023: a `GET /openapi.json` that answers other than 200 still stops `runcoach sync` before
  its first upload and `runcoach sync tags` before it sends anything, but now names the status,
  "the API answered N at /openapi.json", with the run's retry command (`runcoach sync --since
  <day>`, or `runcoach sync tags --since <day>`), instead of the line saying the API does not
  support the switch or race tags. That line is kept for a 200 document that lacks the operation.
  `runcoach sync laps` checks the same way.
- F022: a downloaded zip holding more than 64 entries (`zip_too_many_entries`) or whose entries
  declare more than 200 MB in total (`zip_over_budget`) is a failed item, permanent, and none of its
  entries is read or uploaded. An entry named as a folder (ending in "/") that holds data is now a
  failed item (`zip_directory_with_data`, permanent) instead of being dropped; an empty folder entry
  is still skipped. `runcoach sync` and `runcoach sync laps` read zips through the same reader.
- A file whose records carry developer fields the adapter cannot resolve now keeps its session name
  (the workout's name, else the profile's): the name was replaced by the last such field's name, so
  `dev_fields_run.fit` stored "Stryd Temperature" instead of "Run". A session already stored keeps
  the name it was stored with.

## 2026-10-15 — Sprint 018: Race tags and threshold pace

### Race tags from Garmin Connect

F023: races are marked in Garmin Connect. Marking an activity's event type as Race in Connect, time
trials included, is how a race is marked: sync reads that mark and sets `activity_tag` `race` on the
stored run it matches; any other event type clears a `race` tag the run carries. Nothing in runcoach
sets the tag by hand, and the FIT file does not carry Connect's event type.

`runcoach sync tags [--since YYYY-MM-DD]` reads race tags for stored runs: it lists Connect
activities for the range (default today and the 29 days before it) and downloads nothing. To tag
races already in the store, run the backfill once: `runcoach sync tags --since 2016-01-01`. Before it
opens the Garmin client it checks that the API's `/openapi.json` lists `setRaceTags`; an older API is
sent nothing ("the API does not support race tags: update it and restart the API"), exit 1. It never
reads or writes `sync-state.json`. `runcoach sync --since X tags` is a usage error naming `sync tags
--since`.

`runcoach sync` re-reads race tags for the last 30 days after its uploads: once the uploads end
without a stop (failed items do not prevent it), it reads tags from the earlier of its start and
29 days before today, to today, so a run uploaded in a sync is tagged in that same sync. It reuses its upload
listing when that covers the window, else it lists once more, and reads `/openapi.json` once per run.
When it reuses its listing, a summary it cannot read is reported twice, as a failed upload and as a
skipped tag.

Both commands send one item per listed running-family or `other` activity that is not manual (once
per `activityId`, oldest first, in batches of 500) and print `Race tags: tagged N, cleared N,
unchanged N, not stored N, mismatch N, ambiguous N, other tag N, skipped N`, then one line per race
not stored, mismatched or ambiguous and per skipped activity. An activity whose `eventType` or
`startTimeGMT` cannot be read is skipped and reported, never sent, so a listing hiccup cannot clear a
tag. A login needed prints the login message; Garmin not answering or the listing failing prints its reason and `Race tags not read: run
runcoach sync tags --since <day>`; an API error on a batch keeps the batches before it and prints
`Race tags stopped at <day>: run runcoach sync tags --since <day>`. Each exits 1; races not stored,
mismatched or ambiguous and skipped activities do not change the exit code.

`PUT /race-tags` (operation `setRaceTags`) takes 1 to 500 items, each `connect_activity_id`,
`start_time`, `distance_m`, `duration_s` and `race`, and answers each item's outcome and every
outcome's count. `start_time` is UTC to the whole second, `YYYY-MM-DDTHH:MM:SS` ending `Z` (as sync
sends it) or `+00:00`; another zone or a fraction of a second is a 422. An item matches the stored
running sessions that start on that second, resting captures excluded, and is confirmed by distance
and duration, each within 1 % of Connect's value: one agreeing candidate is tagged (`race`) or
cleared, a single disagreeing candidate is `mismatch`, and several candidates without exactly one
agreeing are `ambiguous`; both leave the store as it is. A zero distance or duration is accepted and
agrees only with a stored 0; a null never agrees. A run carrying another tag is left as it is
(`other_tag`). Only `activity_tag` is written, in one transaction; re-sending the same items reports
what was tagged or cleared as `unchanged`.

### Threshold pace from tagged races: `GET /state` and `runcoach state`

F024: the system serves its first owned fitness estimate, functional threshold pace, from the races
and time trials the athlete marks Race in Garmin Connect. A race qualifies when it is a running
session tagged `race`, lasting 1200 to 3600 s (`timer_time_s`, else the summary duration), flagged
neither `distance_regressed` nor `smart_recording`, with a finite GAP pace above zero. Degraded GPS
excludes no race (its fraction is shown for each race used), and a race with no altitude counts at
its flat pace.

The qualifying races are replayed oldest first through spec/04's scalar Kalman filter, in log speed,
with four constants the user ruled on 2026-10-14 (spec/04 section 4.3.4, `research/00` REG-31): a
typical error of 2.5 % of speed for every race; an error that doubles over 42 days without a race;
an 80 % interval; and a label that reads `high` while the error is no wider than one fresh race,
`medium` until it has doubled, and `low` above. Before the first qualifying race there is no
estimate: no population threshold pace is held, in tension with `research/00` IND-03 (IDEA-161).

`GET /state` (operation `getState`, now `x-readiness: implemented` in `contracts/openapi.yaml`; a
response validator in the tests checks served estimate and unavailable bodies against the
contract's `Determinant` fields) serves one determinant, `functional_threshold_pace`: its pace in
s/km with the 80 % interval (fast end first) and label, `error`, every race used (`efforts`: start,
duration, GAP pace, GAP coverage, degraded-GPS fraction and the gain it entered with), every tagged
running race excluded with its reason (`outside_threshold_band`, `distance_regressed`,
`smart_recording`, `gap_pace_unavailable`, `summary_unreadable`, `quality_flags_unreadable` or
`features_unavailable`), and `parameters`, the constants. With no qualifying race `estimate` is null
and `unavailable` is `no_qualifying_effort`; when a race's GAP pace makes the estimate overflow, it is
`estimate_not_finite`. `trend` is `unknown`, `readiness` and `gap_to_goal` are null, and the response
carries the athlete's `timezone`. `as_of` takes a zoned date-time or a `YYYY-MM-DD` date (the end of
that day in `athlete_timezone`, today's date clamped to now); a later date, a naive or future
date-time, a basic or week-form date and an unparseable value are 422. Nothing is stored: every
request recomputes, so a race untagged in Connect drops out at the next read after sync clears its
tag. F017's `rtss` still reads `no_threshold_pace`.

The short-races warning: when every race used lasted under 30 minutes, `short_races_only` is true. A
20 to 30 minute race reads threshold 5 to 6.5 % fast, so a history of 5Ks alone can read `high` while
too fast; the 2.5 % error is kept, and a 10K race or time trial corrects it.

`runcoach state [--as-of X]` prints `Threshold pace 4:22/km (80 %: 4:15-4:30), high, from 2 races,
the last on 2026-09-20`, the short-races warning when the flag is set, one line per race used (date,
duration, GAP pace, gain, degraded-GPS share) and one per tagged race excluded, its reason in words
(for example "not 20 to 60 minutes long"), with dates in the response's `timezone`. With no
qualifying race it prints how to tag one (`Threshold pace unavailable: no tagged race of 20 to 60
minutes. ...`); when the estimate is not finite it says a race's grade-adjusted pace is out of range
and still lists the races used. Both exit 0; an unreachable API exits 1. `runcoach status` behaves
as before; both help texts say what each shows.

Known issue: a race enters at the GAP pace and timer duration of its whole activity, so a warm-up and
cool-down saved in the same activity as the race make the race read slow, and can push a race past
3600 s and out of the band. On the athlete's store the 2026-09-30 race, about 6 km at 4:20-4:30/km
between a 2.2 km warm-up with a stop and a 2 km cool-down, entered at 5:02/km and the estimate read
5:01/km. Finding the raced part of an activity is IDEA-165.

## 2026-10-13 through 2026-10-14 — Sprint 017: Garmin Connect sync

### Saved loads and dated HR entries

- Deleting a session recomputes no other saved load: a load that borrowed a value from that session's
  file (`source` `session_file_dated`) keeps its `session_id` and value, naming a session no longer
  stored, until it is recomputed. The `session_id` description in `SessionLoadHrInput` says so.
- `POST /sessions/{session_id}/load/recompute` builds and checks its response before it replaces the
  saved load, so a computed body it cannot serve is a 500 that leaves the saved load as it was.
- `POST /me/hr-history` takes the write lock before it reads whether the field and date exist, so a
  second write of the same pair at the same moment waits for the first and then replaces it (200)
  instead of failing with a 500.
- `runcoach import DIR` stops at a subfolder it cannot list, instead of skipping it silently: it
  prints `could not zip DIR: <the error>`, exits 1, uploads nothing and leaves no temp zip.

### Garmin Connect sync

F022: `runcoach sync [--since YYYY-MM-DD]` fetches new runs and Health Snapshots from Garmin Connect
and uploads them to the API, which must be running. The range starts one day before the local date
of the newest stored run or recognised resting capture (`activity_tag` `resting_hrv_check` or
`health_snapshot`), or 30 days back counting today when there is none, and ends today; a newest date
after today is replaced by today with a warning naming the session. The start moves earlier when
the sync state says so: it is the earliest of that store date, the day before the last sync that
completed (reached the end of its range) and the oldest day that still has a failed item, so a
temporary failure (a Garmin 5xx or 408 on a download, an API 5xx or other failed reply but a 400
or 413, a download that is not a readable zip, an empty activity zip, an entry that cannot be read)
is retried on every run until it is fetched, and days skipped while sync was stopped are fetched
even after a newer item reached the store another way. A permanent failure, one that fails the
same way every time (an entry over 50 MB, encrypted, or compressed with anything but stored or
deflate, a file the API rejects as invalid with a 400 or as too large with a 413, a Garmin 4xx on a
download other than 401, 403, 404, 408 and 429, an activity summary that is not an object or lacks
or has an unreadable type, id or start time), is reported as failed with exit 1, and its line says
`later runs do not return for it`: a later run whose range still covers its day fetches it and
reports it again, but its day is not remembered, so no run goes back for it. A stop never drops a
failed day it did not reach: when the run had fetched past the oldest failed day, the next run
starts no later than the day the stop came on, since a newer failed day may lie after it.
A completed run that started after the day after the last completed sync (a `--since` past an
unfetched gap) does not move `last_completed`. The state is `~/.runcoach/sync-state.json`, beside
the CLI config file and not in `garmin/`, so `sync logout` keeps it: `last_completed` and
`oldest_failed`, each a `YYYY-MM-DD` date or null, written at the end of each run that found its
range (a run that stops while finding the range, such as when the API cannot be reached, writes
nothing). A missing or unreadable state file falls back to the store date, with a line naming the
file, and is rewritten; a date in it after today (the clock moved back) is read as today.
`--since` replaces the start; a date after today is a usage error. One activity-list call covers the range; then, day by day oldest
first, the day's Health Snapshot zip and the day's running-family and `other` activities are
downloaded from Garmin (activities as their original files), read in memory (never written to
disk) and every entry uploaded to `POST /sessions` with `runs_and_captures_only` set, so the API stores only
what the archive import would. A manual activity has no FIT file and is listed, not fetched. The
summary counts stored, already stored, skipped by sport, not an activity and no FIT file; each
failed item is printed with a `runcoach sync --since DAY` line that recovers it, and the exit code
is 1 when any item failed. A download that Garmin answers with an HTTP error status other than
401, 403, 404 and 429 (4xx, or 5xx after the library's own retries) is a failed item and the sync
goes on; a 404 is no snapshot for that day, or no FIT file for that activity. A zip entry
compressed with anything but stored or deflate is a failed item, without being decompressed. A
stop (a login needed, including a 401 or 403 for a download or the activity list; a web page where
a download was expected; a rate limit (429); Garmin unreachable, meaning a network error with no
HTTP status at all, also while the saved token is loaded at the start (a reply Garmin made is never
this); the API unreachable; an upload the API did not answer within 60 s, which says so (the next
run reports the item as already stored if the API stored it); any other error on the activity list, which has no item to fail, or
while the saved token is loaded, which reads `Garmin: <reason>`; an API whose `/openapi.json` does
not list the switch) prints the summary so far and its message,
uploads nothing more and exits 1; the switch is checked through `GET /openapi.json` before the
first upload, so an older API is sent nothing.

F022: `runcoach sync login` asks for the Garmin email, the password (not echoed) and, only when
Garmin asks, the MFA code, and saves the token in `~/.runcoach/garmin/` (`garmin_tokens.json`,
beside the CLI config file) only once Garmin accepts the login; a failed login keeps any saved
token and says what went wrong: Garmin refused the login, Garmin could not be reached (every login
attempt failed with a network error), Garmin is limiting requests, or `Garmin: <reason>`. The email and password are never stored. `runcoach sync logout` deletes the token file; it
does not revoke the token at Garmin, which stays usable until it expires or is revoked there.

F022: the route is unofficial (spec/02 section 2.7.3): `sync` uses the third-party
`garminconnect` library, not an API Garmin offers, so it may break when Garmin changes its login,
and its use is at the account holder's own risk under Garmin's terms. On Windows the token file is
not protected by file permissions, only by the user profile's own permissions: anyone who can read
it can use the Garmin account until the token expires.

F022: installing. The library is the optional `garmin` extra of the CLI (`garminconnect>=0.3.17,<0.4`),
which needs Python 3.12 or later: `uv sync --all-packages --all-groups --extra garmin`. On Python
3.11 the extra installs nothing, and `runcoach sync` and `sync login` print that command and exit
1. `sync logout` and every other command work without the extra.

F022: to sync daily, a Windows Task Scheduler entry created from the athlete's own account (the
token lives in that profile), with `runcoach` on the PATH (else its full path in the venv's
`Scripts` folder) and the API running at that time:

    schtasks /Create /SC DAILY /ST 07:00 /TN "runcoach sync" /TR "cmd /c runcoach sync >> %USERPROFILE%\.runcoach\sync.log 2>&1"

Each run appends its output to `sync.log`; a failed item or a stop shows there with its
`runcoach sync --since` line.

F022: `POST /sessions` takes an optional form field `runs_and_captures_only` (bool, default false)
that applies the archive import's rule to the one file. A file the rule keeps answers as before,
201 `IngestResponse` with `filter_applied: true`; one it does not keep is a 200 `IngestSkipped`
(`skipped`, `reason` `non_activity` with the `file_type`, or `skipped_sport` with the `sport`,
`filter_applied: true`) and stores nothing; a `file_id` the screen fails is a 400 with the screen's
detail; the switch with `resting_capture` is a 422. Without the switch the call and every reply are
unchanged, with no `filter_applied` key. Additive in the contract (no version bump).

## 2026-10-12 — Sprint 016: Garmin archive import and dated HR settings

### Garmin archive import

F020: `POST /imports` takes a Garmin "Export your data" archive, or any zip of FIT files, as the
multipart part `file` and answers 202 with the new import in status `queued`; the job then runs in
the background (`scanning`, `running`, then `completed`, or `failed` with `error`). The upload is a
zip by content, not by name: one that does not open as a zip, a zero-byte upload included, is a 400.
While another import is queued, scanning or running the answer is a 409 whose detail names that
import's id; past 1 GiB it is a 413; with no `file` part a 422 (FastAPI's default `{detail}`); an
archive that cannot be written to the data dir, or a worker thread that cannot start, is a 500
naming the cause. A refused request leaves no import row and no temp files. The 1 GiB cap applies to `POST /imports` (and `/imports/`) only:
`POST /sessions` keeps its 50 MB cap. `GET /imports` lists every import newest first, without
`files`; `GET /imports/{import_id}` serves one with its status, progress, counts and `files` rows in
processing order, and is a 404 for an unknown id. A job the previous API process left queued,
scanning or running is marked `interrupted` at API startup and its temp files are removed.

F020: the job screens every FIT file in the archive, and in each zip inside it one level down, by
its `file_id`, and processes the activities oldest first by `file_id.time_created`. It stores runs
and recognised resting captures (`activity_tag` `resting_hrv_check` or `health_snapshot`) through
the same steps as `POST /sessions`; every other activity is skipped and counted under
`skipped_sport` by the sport its file names, and writes nothing to the store but its report row. A
FIT file that is not an activity is counted under `non_activity`, an entry that is not a FIT file
under `not_fit` by extension, and an inner zip that cannot be read under `unreadable_archives`. A
file already in the store is `already_stored` with the existing session id; a file that cannot be
screened or stored is `failed`, and the import goes on: a file the pipeline refuses carries the
status and detail `POST /sessions` would give, a file that cannot be screened a null status and the
scan's reason (an encrypted or unreadable entry, an unreadable or untyped `file_id`), and any other
failure a null status and "database is locked" or the exception's type and message.
Entry names are labels in the report only and are never extracted to a path.

F020: `runcoach import PATH` uploads a zip, or zips a directory into a temp file (removed whatever
the outcome) and uploads that, then polls the import and prints its progress and final report.
`runcoach import-status [ID]` prints the status and report of the import ID, else of the newest.

F020: new tables `imports` (one row per job) and `import_files` (one report row per activity file,
or per FIT file that could not be screened; a row outlives a session deleted later). Sessions gain the nullable `import_id` column, served by
`GET /sessions/{session_id}`: the id of the import that stored the session, null for a session
uploaded through `POST /sessions`. Existing sessions keep a null `import_id`; nothing is
backfilled. spec/02 section 2.6.1 now says the import id, not `ingested_at`, tells backfilled
sessions from incrementally arriving ones.

### Dated HR settings

F021: a run whose file lacks resting, max or threshold HR now borrows the setting in effect on the
run's own date, not today's anchor (spec/03 section 3.1, spec/04 sections 4.1 and 4.2.7; user ruling
2026-10-11). The value used is the latest of the stored files carrying the field dated at or before
the run (max and threshold from running files only, as F016 reads them) and the athlete's dated
entries effective on or before the run's local date in `athlete_timezone`; a file and an entry on the
same local day: the file wins. With neither, it is F016's anchor as before. Sex still comes from the
file, else today's anchor.

- `POST /me/hr-history` stores a dated entry `{field, value, effective_from}` for
  `resting_hr_bpm`, `max_hr_bpm` or `threshold_hr_bpm` (201 with its `entry_id`; a second entry for
  the same field and date replaces the value, keeps the `entry_id` and answers 200; a future date,
  another field or a value `PATCH /me` refuses is a 422). `GET /me/hr-history` lists the entries by
  field, then date; `DELETE /me/hr-history/{entry_id}` removes one (204; unknown id 404). The entries
  live in the new `hr_history` table, created by `init_schema`; `GET /me` and its anchors are
  unchanged by them.
- `POST /sessions/{session_id}/load/recompute` recomputes one session's load with the current files,
  entries and anchors, replaces the saved body and its `load_value` in one transaction, and returns
  it with `changed` (unknown id 404; a session with no saved load gets one).
- `inputs.<field>.source` gains `session_file_dated` (an earlier stored file, named by `session_id`)
  and `history` (a dated entry, with `entry_id` and `effective_from`); every HR input gains
  `out_of_period`, true when no stored file starting at or before the run (a running file, for max
  and threshold) and no entry effective on or before its local date carried the value, and the
  anchor borrowed came from a later file. A body saved before this release reads back with those keys at
  their defaults (`out_of_period` false, `entry_id` and `effective_from` null).
- CLI: `runcoach profile history add <field> <value> --from YYYY-MM-DD`, `runcoach profile history
  list` and `runcoach profile history remove <entry_id>` manage the entries; `runcoach loads
  recompute` recomputes every running session, printing progress every 100 and a summary
  (recomputed, changed, out of period, failed); exit 1 when any failed or the API is unreachable.
- The contract adds the four operations as `implemented` and the new `SessionLoad` input keys,
  additively (no version bump). Its header no longer lists the implemented endpoints: each
  operation's `x-readiness` says whether it is served.

Existing saved loads change only when recomputed: entering, replacing or deleting a dated entry, a
`PATCH /me`, or a later upload or import moves no saved body. That holds for an upload or import
that stores files dated before runs already stored: those runs keep their saved loads although the
run-date lookup would now pick the earlier file. After entering the history or importing older
files, run `runcoach loads recompute` to apply them to the runs already stored.

## 2026-10-11 — Sprint 015: list sessions, moving gaps and the comeback mark

### Added

IDEA-143: `GET /metrics/load` marks a comeback after a long break (spec/03 section 3.5.3; user
ruling 2026-10-10). A stretch of more than 21 consecutive empty local days (no counted and no
uncounted run; an excluded ride or capture does not end it) that ended in a running day on or before
today is a gap: the chart lists every one in the new `gaps` field (`first_empty_day`,
`last_empty_day`, `empty_days`, the whole history whatever `from` and `to` are), and each day gains
`after_gap`, true on the first running day after a gap and the 41 days after it. The recursion is
unchanged, so every served `ctl`, `atl` and `tsb` is what it was: no re-seed, and `provisional` is not
reused. A stretch still open today is listed nowhere and marks nothing. Both fields are additive in
the contract (`LoadChartGap`, no version bump).

F019: `GET /sessions` lists the stored sessions newest first (`start_time` descending, ties by
`session_id` descending), cursor-paged: `limit` defaults to 50 (1 to 200, else 422), `next_cursor`
is URL-safe base64 of the last row's `start_time` and `session_id` and is passed back as `since`
(a cursor that does not decode to that shape is a 422 with FastAPI's default `{detail}` body), and
it is null on the last page. Each row carries `session_id`, `start_time`, `sport`, `activity_tag`,
`name`, `distance_m`, `duration_s`, `avg_pace_s_per_km`, `quality_flags` and `workout_id` (always
null); the three numbers are the same recorded time and distance `GET /sessions/{session_id}/features`
serves, computed by the same segment rule, and null for a session not stored as running, a run whose
records count no segment, or a row whose records could not be read (the page is still served). The
contract's `listSessions` is now `x-readiness: implemented` and `SessionSummary` gains `name` and a
`required` list; the shared `Since`, `Limit` and `Page` components are unchanged.

F019: `runcoach sessions` prints the 50 newest sessions, one line each: the display name (`name`,
else the sport, followed by the start date and time in the computer's local zone), the sport, the
distance in km, the duration as h:mm:ss, the pace as m:ss/km and the session id, with "-" for a
null value. Names print as stored, with no truncation, except that a control character prints as
`?` so each session stays one line; the stored and served name is unchanged. `--limit N` prints N,
`--all` prints every page; an empty store prints "No sessions
stored." and exits 0.

F019: sessions gain the nullable `name` column, saved at upload as the FIT `workout.wkt_name`, else
`session.sport_profile_name` (an empty or whitespace-only value falls through; null when neither has
one). A session stored before this version has no saved name, so it lists under the profile name
already stored in its `context.provenance.sport_profile_name`, else null; nothing is backfilled.
Startup adds the index `records_session_id_t` on `records(session_id, t)` with `CREATE INDEX IF NOT
EXISTS`, so a page of 50 reads each row's records through the index instead of scanning the table.

### Changed

IDEA-126: a recording gap over 5 s across which the device distance advanced at 0.5 m/s or more
(`dd / dt`, both distances present, no length cap) is a moving gap: the runner kept going while the
watch wrote nothing (spec/02 section 2.4.1, spec/03 sections 3.3.1 and 3.4.1; user ruling
2026-10-10). It now counts in full toward `duration_s` and `distance_m` (and so toward the pace, GAP
and the `GET /sessions` row), reconstructed distance advances across it by the ground covered (the
gap segment is graded like any segment, from the altitude records inside its ±25 m window, so a
gap over about 50 m has no grade and falls back to raw pace with `gap_unavailable`), and the
session's features carry the `moving_gap` flag. The heart
rate, cadence and power at its start are carried across its whole span into `avg_hr_bpm`,
`avg_cadence_spm`, `avg_power_w` and HR-TRIMP's `hr_time_s`; nothing is interpolated. NGP still
splits its blocks at every gap over 5 s, moving or not. Decoupling is unchanged: moving gaps stay
out of it, and the per-segment `moving_gap` field of the in-process segment rows lets the decoupling
feature decide. A slower gap over 5 s (a pause or standstill) still contributes nothing. No stored
session holds a moving gap, so no saved load was recomputed or refilled.

## 2026-10-09 — Sprint 014: saved session load and the load chart

### Added

F017: `GET /sessions/{session_id}/load` serves a stored session's training load (spec/03 section
3.4): `hr_trimp` (the Banister exponential TRIMP over `hr_time_s`, the session's running time with
usable HR, never stopped time), the threshold-hour reference on the session's own sex coefficients,
`session_load` on the "threshold hour = 100" scale with its `driver`, and `rtss` and `srpe`
unavailable as `no_threshold_pace` and `no_rpe` until threshold pace and an RPE input exist. The
load is computed in the upload's own transaction, after the profile update, and saved with every
value used: per field (`resting_hr_bpm`, `max_hr_bpm`, `threshold_hr_bpm`, `sex`) the value the
session's own FIT file carried, else the anchor in effect at upload with its version; a later
anchor change leaves the saved body unchanged, and a run is corrected by delete and re-upload,
which removes the saved load too. Sessions gain the nullable `timer_time_s` column (the FIT
`session.total_timer_time`), and `inputs` reports `hr_time_s`, `avg_hr_bpm`, `timer_time_s`,
`hr_time_fraction` and each value used with its source. Sessions stored before this version get
their load from a one-time fill at first start, the store's first startup data write: each session
without a saved load is computed and saved as an upload would, with `timer_time_s` copied from the
session's stored summary; a second start changes nothing. A fault computing or saving a load fails
the upload with a 500 and rolls it back, and stops startup naming the session. The gates, in order,
first match wins: `sport_not_running`, `declared_capture`, `no_hr`, `missing_anchor` (with
`unavailable_fields`), `order_conflict` (the order rule re-applied to the values used),
`avg_hr_below_resting` / `avg_hr_above_max`, `wrist_hr_threshold_unknown`, `wrist_hr_at_threshold`
(a session whose HR source is not a chest strap is flagged `wrist_hr` whatever the outcome and
refused at or above the usable threshold by average HR) and `not_representable` (an entered value
that does not convert to a finite float, or a max - resting that is not a positive finite float);
after TRIMP, `session_load` is `no_threshold_hr` or `threshold_order_conflict` without a usable
threshold, or `not_representable` when threshold - resting collapses in float. `flags` carries
`wrist_hr` and `sex_defaulted`. The operation is `getSessionLoad` in the contract. A stored
session with no saved load answers a 404 that says so, distinct from an unknown id.

F018: `GET /metrics/load` serves the fitness, fatigue and form chart (spec/03 section 3.5): for
each local date in `athlete_timezone` from the first running session to today, the day's `load` (the
sum of the saved loads of its counted runs), `ctl` and `atl` (EWMAs at the fixed 42/7 constants) and
`tsb` (yesterday's CTL minus yesterday's ATL), with the runs the day counted, the runs it could not
count with their reason, and the sessions it excluded (non-running sports and declared resting
captures). A day whose runs all have no load moves like a rest day and is `marked`. Both curves
start at the `seed`: the average daily load over the first 42 days of history, or over all of it
when shorter, with those days `provisional`. `from` and `to` bound the range; `from` after `to`, `to`
after the local today, or a malformed date is a 422. A store with no running session answers 200
with `first_day` and `seed` null and `days` empty. The operation is `getLoadChart` in the contract;
the planned `getLoadSeries` at `/plan/load` stays planned. spec/03 section 3.5.2 now says a run
with no load is never a 0 and a no-load day is treated as a rest day and marked; section 3.5.3 seeds
from the average daily load (no longer "average weekly load") with no switch at six weeks; section
3.5.4 says the 42/7 constants are fixed, no longer "exposed for tuning".

## 2026-10-07 through 2026-10-08 — Sprint 013: athlete profile and HR anchors

### Changed

IDEA-132: the task-ID sweep judges each hit by the worst of every commit in the sweep range that
added or removed a line of the file naming the ID, plus the commit blame names for the line, in
place of the similarity walk-back; another task's edit of such a line fails every hit for that ID
in the file, and a range whose base is not a strict ancestor of its head exits 2. The sweep also
exits 2 on a range that compares no file, rather than passing having judged nothing. A range with
the wrong IDs is not detected (an accepted limit, the user's ruling, 2026-10-07): the sweep knows
a task's commits only by their scope, which this project does not require.

### Added

F016: each stored session keeps the seven athlete profile settings its FIT file carried, read from
the first `user_profile` and `zones_target` messages: `sex`, `body_mass_kg`, `height_cm`,
`resting_hr_bpm`, `garmin_activity_class`, `max_hr_bpm` and `threshold_hr_bpm` (spec/02 section
2.2.1). A FIT invalid value, a missing field or message, a 0 or negative value for the five numeric HR
and body fields, and a non-finite body mass store no value; FIT `gender` 0 is `female`, and `garmin_activity_class` is the raw integer.
The athlete's entered values are kept one row per change. Each profile field's effective value,
for every field but `garmin_activity_class` (stored per session only, never resolved or served), is
the latest stored file that carries it, by session start time (for max and threshold HR, running
sessions only), else the latest entered value, else unavailable (spec/01 section 1.3; research/00
PRIN-28 admits the seven settings as profile inputs). spec/04 section 4.2.7 now seeds HR_max from
the profile, says a latest-file value can go down, and names no age-based max-HR formula (IDEA-138).

F016: `GET /me` returns each profile field's effective value, its source (`fit` with the session,
or `entered`) and any entry a file value shadows, plus the resting, max and threshold HR and sex
anchors, each available with a version or unavailable as `missing` or `order_conflict`, beside
the athlete's `id`, `display_name`, `units` and `created_at` (one settings row, seeded at startup
with `display_name` null and the default units). A store whose anchor version log does not hold a
served value is a 500 that names the repair: restarting the API repairs the log. In the contract,
`getMe` is `implemented`, inherits the global `bearerAuth` like the session operations, and lists
no 401. `Athlete`'s `sex` and `birth_date` change from scalars to per-field entries; that shape
change is accepted only because `getMe` was planned, and `createAthlete`'s 201 still points at
`Athlete`. `OnboardingInput` still names the weight `weight_kg`, where `Athlete` names it
`body_mass_kg`: two names for one field, flagged for the UI project.
`PATCH /me` stores entered values, one per field sent (`null` clears a field; `{}` changes
nothing), sets `display_name` and `units` (all three), and returns the same shape. It answers 422,
writing nothing, for an unknown field, a units object missing a key, or null, an HR value that is not a whole number above 0 (`true`,
`"188"` and `188.5` included), a body value that is not a finite number above 0, a `sex` outside
the enum, or a `birth_date` that is not a `YYYY-MM-DD` date or lies after today in
`athlete_timezone`; ordering across fields is left to the anchors. A JSON body carrying a `NaN` or
`Infinity` token that fails validation is a 422 that echoes the token as text. In the
contract, `updateMe` is `implemented`, inherits `bearerAuth` and lists no 401, and
`AthleteProfileUpdate` gains the seven entered fields; it and `UnitPrefs` refuse unknown keys.
`runcoach profile show` prints them, and `runcoach profile set` enters or clears them; it refuses a
non-finite body mass or height with an error before sending anything. `init_schema` holds the write
lock across its anchor version sync, so an upload and a `PATCH /me` that run at the same time no
longer log a stale anchor version.

Tests: a fixture whose name lacks a lowercase `.fit` suffix fails the fixture provenance tests, so
a file named `X.FIT` cannot escape the case-sensitive census globs on Linux.

### Migration required

F016: sessions stored before this change carry no profile values, and nothing is backfilled.
Uploading an already-stored file again returns 409, so to fill a session's values the athlete
deletes the session and uploads the file again. Until the newest files are re-ingested, a
pre-change row's empty values read as "this file had no value", so the profile can come from an
older file, or from an entered value.

## 2026-10-06 — Sprint 012: fixture provenance, hilly runs and chest-strap inference

F015: ingestion reads `hr_source` as `chest_strap` when a file has no RR stream but has HR and a
connected heart-rate sensor: any `device_info` entry whose device type is heart_rate and whose
`source_type` is antplus or bluetooth_low_energy (spec/02 section 2.4.2 step 1, as built in
`mapping._infer_hr_source`). No serial is needed, and `hr_sensor_serial` stays ANT+ only. RR present
still reads `chest_strap`; HR with no RR and no such entry still reads `wrist_ppg`; a file with no HR
is unchanged. Five corpus files move from `wrist_ppg` to `chest_strap` (`sample_run`,
`wrist_ppg_run`, `hilly_long_run_17k_fr945`, `strap_health_snapshot` and
`strap_health_snapshot_hrv`). The three runs among them lose their `cadence_lock` sample tags (154,
157 and 36 samples), so F013's `avg_hr_bpm` on those runs now counts the samples it used to exclude.
On the two Health Snapshots, `chest_strap` names the producer of the HR stream; their HRV source is
still their tier (`hrv_source_tier = health_snapshot`, `rr_source = health_snapshot_ppg`).
Known limitations: a strap paired but not worn reads `chest_strap`, so a wrist session recorded with a
strap connected escapes the cadence-lock check. So does a session from an external optical sensor
connected over ANT+ or Bluetooth Low Energy (an optical armband, or a watch broadcasting wrist HR),
because the heart-rate device type does not tell optical from ECG. A strap that drops out
mid-activity marks the whole session `chest_strap`. research/00 is amended to match: REG-24 names
both chest-strap signatures (RR presence, or, with no RR, a connected ANT+ or Bluetooth Low Energy
heart-rate sensor with a positive heart rate), REG-24's Not clause excludes only a resting capture's
HRV source, and REG-23 and REG-09 name the three accepted limits in their Not clauses (R16 in the
F008 decisions reference). F015 changes neither the key set of `GET /sessions/{id}` nor the contract.

### Migration required

Sessions stored before this change keep their stored `hr_source` and `cadence_lock` sample tags;
nothing is backfilled. Deleting such a session and re-uploading the original file re-derives both,
under the same session id (a duplicate upload is refused with 409, so the delete comes first).

### Added

F014: `runcoach-api/tests/fixtures/README.md` holds a provenance table for every fixture (kind,
recording mode, devices, positions, run proof). A test compares kind, mode and run proof with a
copy of the F014 reference rows it keeps, and positions, devices and each mode's recording interval
and pause lengths with the decoded files. Two real hilly runs join the corpus with positions
stripped, `hilly_run_8k_fr945` and `hilly_long_run_17k_fr945`, pinned against the GAP oracle and the
watch's own time and distance totals. A new fixture that still carries positions fails the
provenance test unless it is on the allow-list, and `tests/support/strip_fit_positions.py` refuses a
source with a bad CRC and will not overwrite its source or an existing file. F013's NGP premise,
that device speed absorbs GPS distance jumps, now cites real runs (spec/03 section 3.3.3 and
`metrics/ngp.py`): on three real runs device speed stayed continuous through `strap_run_hrv`'s
25.4 m and 40.2 m one-second jumps, `hilly_run_8k_fr945`'s 11.7 m GPS-acquisition jump and
`hilly_long_run_17k_fr945`'s 8.6 m jump (a jump is a 1 s step over device speed × dt by more than
5 m, as the F014 reference defines it). A device-speed spike is still unseen on a run: the corpus's
one spike is in a resting sample, and IDEA-124 holds it open. Two learnings rules ask that only
real-activity fixtures be cited as run proof and that features reading the time base name their
recording-mode population.

IDEA-122: a third learnings rule, `no-later-task-ids-in-durable-text.md`, says durable text never
names a later task of the same sprint, and `runcoach-api/tests/support/sweep_sprint_task_ids.py`
finds such sentences in a sprint's diff. The sprint's last-wave release gate runs the sweep with
`--strict` and the sprint's own ID range.

### Changed

IDEA-119: the served `DatasetSummary.tier` description and the contract's datasets tier now say the
connected heart-rate sensor's serial is stored but no rule reads it, so a per-unit key is later work.

## 2026-10-04 — Sprint 011: grade-adjusted pace and session descriptors

F013: `GET /sessions/{session_id}/features` serves each running session's grade-adjusted pace (GAP),
normalized graded pace (NGP) and the spec/03 section 3.2 descriptors, computed on read from the
stored canonical records. Nothing is stored and no table is added, so a deleted session has no
features: the route returns the 404 envelope of `GET /sessions/{id}`. The as-built rule: the time
base is recorded time (consecutive records with 0 < dt <= 5 s form a counted segment; a longer
segment is a break that contributes neither time nor distance; a dt = 0 duplicate contributes
nothing; a decreasing distance contributes 0 m and flags `distance_regressed`). The gradient is
taken over +/-25 m of reconstructed distance and clamped to +/-0.45 before Minetti's cost curve;
clamped segments count in `grade_clamped_fraction` and flag `grade_clamped`. GAP is the
distance-weighted mean, so `avg_pace / gap_avg_pace` is the mean g and flat ground leaves pace
unchanged; an ungraded segment contributes at g = 1 and `gap_coverage` reports the graded share,
with `gap_unavailable` flagged when it is below 1. NGP is the fourth-power mean of device speed
times g over 30 s windows within contiguous blocks (a block of fewer than 30 records adds nothing; a
record reached by a dt = 0 segment is left out and does not split its block; a 52 m one-second
distance jump cannot move it). `gps_degraded_fraction` reports and excludes nothing; the session's
`quality_flags` lead `flags`, `smart_recording` first. Every feature is `{value, unavailable}` with
exactly one side set; the reason codes are `sport_not_running`, `no_records`, `no_counted_segments`,
`no_distance` (a zero distance is never served as 0.0), `no_30s_block`, `no_motion`,
`no_heart_rate`, `cadence_lock`, `no_cadence`, `no_power`, `mixed_power_models`, `no_altitude` and
`not_recorded`. A non-running session is a 200 with every feature `sport_not_running`. The contract
gains `getSessionFeatures` (`x-readiness: implemented`) and the `SessionFeatures` component, whose
`duration_s`, `distance_m` and `avg_pace_s_per_km` are the quantities `SessionSummary` names:
recorded time, not elapsed. The key set of `GET /sessions/{id}` is unchanged.
Known limitation: a gap over 5 s while the runner keeps moving (smart recording, a GPS dropout)
is dropped from time and distance while its altitude change still enters the gradient window, so
`duration_s` and `distance_m` read low, GAP pace reads fast and NGP high for such runs, until a
follow-up feature treats moving gaps.

## 2026-10-03 — Sprint 010: per-unit sensor identity at ingestion

F007 (T248): the `sessions` table gains a nullable `hr_sensor_serial INTEGER` column, and
`models.Session` the matching `hr_sensor_serial: int | None = None` field, carried through the
insert path. It holds the serial of the ANT+ heart-rate sensor that was *connected* when the
session was recorded — that sensor's own unit serial (usually a chest strap; a watch broadcasting
its optical HR over ANT+ counts too), not the recording watch's (`source_device`). It records the
pairing, not the HR stream's provenance: `hr_source` is inferred (spec/02 section 2.4.2) and can read
`wrist_ppg` while a strap was connected, so the two fields can disagree and neither proves the
other. `NULL` means **unknown**, never "no sensor".

**No backfill.** Nothing fills `hr_sensor_serial` for sessions stored before this column existed,
and the app keeps no FIT bytes, so such a row stays `NULL` unless the athlete deletes the session
and re-uploads the original file: the re-ingest derives the same `session_id` (F007 AC5) and stores
the serial. Any later consumer must treat `NULL` as unknown. An existing database gains the
column in place through `db._reconcile_columns` on the next `init_schema` (app startup or any
ingest), with every row preserved — the same automatic reconcile that landed `resting_rmssd_ms`, so
no migration step is required.

F007 (T249): ingestion resolves and stores `hr_sensor_serial`. The rule, as built in
`mapping._resolve_hr_sensor_serial`: collect the distinct non-null `serial_number` values over the
file's `device_info` entries with `source_type` antplus and `antplus_device_type` heart_rate;
only a positive integer counts, and anything else a non-conforming writer sends (a 0, a tuple, a
string) is discarded. Exactly one distinct serial is stored; none, or two or more distinct
serials, store `NULL`. There is no fallback to the watch's (`creator`) serial or to a sibling channel of the same strap, and
firmware, manufacturer and product are not part of the identity, so a firmware push cannot split
one sensor into two. A Bluetooth (BLE) strap stores `NULL`: only ANT+ entries are read. Nothing
reads the column, and it is absent from `GET /sessions/{id}`.

## 2026-09-30 through 2026-10-03 — Sprint 009: research/00 citations, recency tolerance, review hand-off

F009: every live citation of research/00 names a rule ID that resolves. A citation gate
(`test_research00_citations_resolve.py`) classifies 268 files as live or record and checks 965
citation rows across five per-root CSVs; records keep their citations. `hrv_trend.py`'s comments
cite rule IDs, in three comment-only commits (one planned, two by review ruling), each
re-measured with byte-identical T162 rows. HRV-25's forbidden-direction population is counted and
pinned (24,099 of 307,500).

F010: `/metrics/hrv` responses serve `thresholds.recency_tolerance_days` (28, read from
`hrv_trend.RECENCY_TOLERANCE_DAYS`), so `selected_reason = higher_fidelity_skipped_stale` can be
recomputed from `datasets[].last_read` and the response alone (research/00 PRIN-12, C33). Additive:
both contract copies describe the new key identically and `info.version` is unchanged. This
reverses IDEA-070's 2026-09-15 decision to narrow the `thresholds` promise instead.

F012: F008's review hand-off is enforced by keys. research/00 splits PRIN-24 (`window_days`) from
the new PRIN-27 (every other unserved verdict-affecting input) and states the coverage-gap leading
stretch as HRV-85. Four old-meaning keys guard the retired readings, and the rule file records
the vocabulary, round-naming and history policies. IDEA-103 and IDEA-106 are resolved.

No API behaviour change beyond F010's additive key; `info.version` is unchanged. The suite grew
from 2761 to 2921 tests, with 0 failed and 0 skipped. Residuals are routed to IDEA-113 to IDEA-116.

## 2026-09-28 through 2026-09-30 — Sprint 008: research/00 downstream sweep

F011: every live document under the downstream roots now states research/00's current rules. No
live document states a meaning F008 changed.

- A census of every old-meaning site came first: `runcoach-api/tests/data/research00_census.csv`,
  now 228 rows, each red on its old text and green after the fix. It covers spec/01 to spec/09,
  research/02, 05 and 06, decisions/01, the development plan and outline, future-directions,
  `.claude/rules/`, the F006 pair and its mirror, the contract (both copies, description-only),
  and src comments.
- `test_research00_downstream.py` scans 58 live files against 54 old-meaning keys, with
  per-feature EXCEPTIONS (F009 owns `metrics/hrv_trend.py`). It reads quotation as CommonMark
  0.31.2 via markdown-it: code spans, fences, S3 quote pairing per paragraph, raw HTML and
  autolinks by the spec grammar. The gate proves verbatim absence. Review added a paraphrase
  sweep of all 54 keys, which found and fixed about 30 further sites.
- `--against` now reports checker-code edits as `# code` lines, and the EXCEPTIONS pin checks
  shape instead of being empty.
- decisions/01 conforms and is pinned from research/00 DEC-01.

There is no API behaviour change, and `info.version` is unchanged; contract edits are
descriptions only. The suite grew from 1901 to 2761 tests, with 0 failed and 0 skipped.
Residuals are routed to F012 (IDEA-106, AC6) and F009 (AC5).

## 2026-09-25 through 2026-09-27 — Sprint 007: research/00 as current rules

F008: `specification/research/00` is the decision authority. It is rewritten as 246 one-sentence
rules under permanent IDs, plus a 33-term Glossary, and split into four files:

- `00-design-decisions.md` holds the current rules only.
- `00-history.md` holds H-01 to H-41, the dated record of what changed.
- `00-traceability.md` maps every inventory row to its rule or rules. Each row records whether the
  meaning changed, the authorizing decision, and the key of the old meaning.
- `00-meaning-review.md` holds an independent critic's verdict on every rule block and Glossary
  term: 822 rows, all `same`, over rounds 1 to 11. Each verdict is bound to the digest of the text
  it judged.

A gate, `runcoach-api/tests/test_research00_traceability.py`, holds all four files. A changed rule
stays red until a new critic round names it. Edits follow
`.claude/rules/project-research00-edits.md`. The decisions behind the rewrite are R1 to R13 in the
F008 decisions reference.

B-CR-001: each span guard of the claim sweep now probes or abstains by name, strips fenced blocks
on markdown-it's fence tokens, and has a red case.

There is no API or contract change, and no migration is required. The suite grew from 1659 to 1901
tests, with 0 failed and 0 skipped. CI now checks out full history (`fetch-depth: 0`).

## 2026-09-18 through 2026-09-23 — Sprint 006: Per-Tier Resting-HRV Datasets

F006: each resting-HRV source tier keeps its own baseline, band, `n` and `established`, and the
verdict is computed against the dataset selected for the day rather than against the one tier that
won a single arbitration. The migration note below was written at the point the break landed
(T152), so a consumer that pulls mid-sprint has the instruction beside the change; the release
notes follow at release.

### Migration required

**`excluded[].reason` no longer carries `off_baseline_tier: <tier>`, and `contracts/openapi.yaml`
moves from `0.1.0-draft` to `0.2.0-draft`** — the sprint's one breaking change to an
`implemented` operation, `GET /metrics/hrv` (`getHrvTrend`). An enum value published as receivable
has been removed, so a client generated from the previous contract that switches on the reason
string, or that validates the response against the old enum, must drop the member.

Why the value is gone rather than merely unemitted: under F005 one tier owned the only baseline,
and every stored row of any other tier inside `[date-66, date]` was listed in `excluded[]` as
`off_baseline_tier: <tier>` — discarded for the verdict. Under F006 a reading of another tier is
**not excluded from anything**: it feeds that tier's own dataset, with its own band. A morning
carrying both a chest-strap capture and a watch snapshot now contributes one reading to *each*
dataset. `research/00` §1.6 requires every stored row in the span to be accounted for exactly once,
so the `included`/`excluded` partition is now **per dataset**: a row is in exactly one dataset's
series or in `excluded[]` with one of the remaining reasons, never both and never neither.

What a consumer sees:

- **`excluded[]` shrinks.** Rows that were `off_baseline_tier` simply disappear from the list; on a
  two-tier history the list can be empty where it held dozens of entries. The remaining reasons —
  `pre_amendment_window`, `null_tier`, `unknown_tier: <tier>`, `unusable_value: <value>`,
  `same_day_later_capture`, `before_reset: <coverage_gap|tier_change>` — are unchanged in meaning.
- **`same_day_later_capture` is now per dataset.** A second capture of tier X on a day is X's own
  re-take whether or not X is the tier reported in `baseline.tier`; under F005 it would have been
  `off_baseline_tier` when X was not the resolved tier.
- **Where the rows went is now visible on the wire** (T159, 2026-09-21, additive; `info.version`
  stays `0.2.0-draft`). `datasets[]` carries one entry per source tier present in the
  **gap-clipped** span — a tier read only before a coverage-gap resumption has no entry at all,
  and its rows are in `excluded` as `before_reset: coverage_gap` — each
  with its own `band`, `n`, `established`, `fidelity_rank`, `last_read`, `week_days`, `week_mean`,
  `below` and its own `reset_on`/`reset_reason`; `selected_dataset` and `selected_reason` name the
  dataset `baseline`/`band` describe — and `verdict`/`below_by` wherever a verdict was asserted, not
  on a selected dataset whose verdict is withheld (`week_not_representative`, or a future day) — and why it was promoted (both null when nothing is selected, which
  `unavailable_reason` does not imply: `week_not_representative` is served with nothing selected
  too, T168); `disagreed_with` names any
  dataset whose judged week reads the other side of its own band, with the judged-week count that
  weighs the name — and is empty whenever `verdict` is `hrv_unavailable`, for any cause (T167,
  `research/00` §5.4 (iii): a disagreement is with a conferred verdict); and `points[].dataset` names the dataset each day's band came from, since
  selection runs per local day. `baseline`/`band`/`included` still describe the selected dataset
  only, exactly as before, and no field that was non-nullable became nullable — a consumer that
  ignores the new fields needs no change.
- **Nothing else on the response moves** in this change: `baseline.tier`, `verdict`,
  `unavailable_reason`, `points[]`, `thresholds` and every non-nullable field keep their shape.

To upgrade a generated client: regenerate from the `0.2.0-draft` contract, or remove the
`off_baseline_tier` member from any hand-maintained enum and treat its absence from `excluded[]` as
"the row is in another tier's dataset", not as "the row was dropped".

### Added

- **A no-regression release gate against shipped F005** (T162, T164). The §1.7 rates are measured
  for both rules over a committed row set: 17,070 rows, of which 8,696 are gated. The provenance of
  that set is pinned to the module's git blob. Every gated rate blocks release, except one named,
  counted exception (below).
- **Three-valued retirement pins** (T160) for every F005 qualifier that per-tier datasets retired:
  - green on shipped F005;
  - red with the qualifier alone deleted;
  - green on F006.
- **Measured sweeps that name their axes** (T161), with capture density crossed on both datasets.

### Changed in review — cycles 1 to 3

- **`disagreed_with` is empty whenever `verdict` is `hrv_unavailable`, for any cause** (T167,
  `B-CR-002`). Before this, a returning athlete's withheld verdict could be served beside a named
  dissenter.
- **The contract's descriptions of the verdict-free responses were corrected** (T168 and review
  fixes):
  - `week_not_representative` had been described in the wrong direction;
  - `selected_reason` claimed a verdict source where none is served;
  - the served cause does not imply a selection: `week_not_representative` can be served with
    nothing selected.
  Only description text changed; `info.version` stays `0.2.0-draft`.
- **AC21 carries its exception** (user decision): the release gate blocks on any worsened §1.7 rate
  save one named, counted exception. `research/00` was amended first.
- Review-cycle record: 3 cycles; 1659 tests passing, 0 skipped; demo probe passing.
  `verify/F006-verdict.md` holds the full gap table.

### Known limitations, carried

- **`DEFERRED_EXCEPTION`**: 64 gated rows where F006 is worse than F005 on the forbidden-direction
  rate (25 rows at `c = 4`, 35 at `c = 5`, and 4 totals) under the independent-instruments
  fixture. It is pinned and may not grow. Owned by IDEA-087.
- **AC22 and AC23 hold only under the sweep's equal-dispersion corpus** (IDEA-089 (b)). The
  no-hysteresis decision (2026-09-21) stands, and the 80 worsened flip cells are a closed set.
- **7 of 24 acceptance criteria are partial.** Each is routed in the verdict. Most are settled by
  the planned research/00 rewrite (F008 → F011 → F010 → F009), which also publishes
  `recency_tolerance_days` (F010).
- Commit `502bb84` is typed `refactor` but changed response behaviour. It is named here because the
  history cannot be retyped.

## 2026-09-09 through 2026-09-18 — Sprint 005: Resting-HRV Trend

F005: the resting-HRV trend verdict on the contract's `GET /metrics/hrv`, computed from F004's
captures and bucketed into the athlete's **local** days. Bucketing into local days is what makes
this sprint a breaking config change — the server now has to know which days are the athlete's —
and the migration note below is the whole of the upgrade path. The migration note was written at
the point the break landed (T088/T089/T090), so an athlete who pulled mid-sprint had the
instruction beside the refusal; everything from *Added* down was written at release, after ten
review cycles had finished with the feature.

### Migration required

**`athlete_timezone` is now a required config field with no default of any kind** — the second
breaking config change, after sprint-004's `resting_hrv_profile_names`, and for the same reason.
`AppConfig` sets `extra="forbid"` and validates on load, so **an `api.toml` written before today
fails startup**: `runcoach-api serve` refuses to start and names the field, and a server booted
directly through uvicorn fails at application startup with pydantic's own
`athlete_timezone — Field required`.

Why there is no default: the trend's 7-day window, its 60-day baseline, the 21-day coverage gap and
same-morning grouping are all measured in the athlete's local calendar, while readings are stored
`+00:00`. A silent `"UTC"` would bucket a 06:00 capture at UTC+13 onto the *previous* day and shift
which readings fall inside the window, with no error anywhere — exactly the failure the
no-defaults rule (F001, ratified) exists to prevent. The zone is validated at load, so an
unresolvable name is a startup failure rather than a per-request 500.

Three ways to upgrade an existing install:

1. **Add one line to `api.toml`.** The value is the zone's IANA name, as in the tz database:

   ```toml
   athlete_timezone = "Pacific/Auckland"
   ```

   An unrecognised name is refused at startup with a message that says so and shows the expected
   form. A file that also predates sprint-004 — missing `resting_hrv_profile_names` *and*
   `athlete_timezone` — is told about both fields in one startup message; add both lines in the
   same edit.

2. **Or set the environment variable**, which overrides the file. Unlike sprint-004's list-valued
   field, `athlete_timezone` is a plain string, so the value is written bare — no JSON, no
   brackets, no quotes:

   ```
   RUNCOACH_ATHLETE_TIMEZONE=Pacific/Auckland
   ```

   Because nothing is JSON-parsed here, IDEA-016's raw `pydantic_settings.SettingsError` traceback
   for an unparseable env value does not arise for this field; a bad value reaches the same
   validator as the file and gets the same message.

3. **Or re-run `runcoach-api init`**, which now takes a required `--athlete-timezone ZONE` flag and
   writes the key. `init` refuses an unknown zone *before* writing anything, so it can never
   produce a file `serve` then rejects. As before, this is the fresh-install path rather than an
   upgrade path: `init` refuses to overwrite an existing config without `--force`, and `--force`
   rewrites `host`, `port`, `data_dir` and `resting_hrv_profile_names` too. For an existing
   install, edit the file.

**A zone can only be checked against a time-zone database.** Python bundles none and Windows ships
none, so `runcoach-api` now declares `tzdata` as a dependency; run `uv sync --all-packages` after
pulling. On a host with no database at all, *every* zone is refused, and the message says that
rather than calling your zone invalid.

**Editing `api.toml` requires a server restart**, as in sprint-004: `db._load_config_cached` is
`@lru_cache(maxsize=1)`, so the config is read once per process.

**The feature demo probes for F001, F003 and F004 now export `RUNCOACH_ATHLETE_TIMEZONE=UTC`**
beside F004's existing profile-names export. They boot a server against the athlete's real
`api.toml`, which lacks the field until this note is followed; none of the three asserts anything
date-bucketed, so the export is hermeticity, not correctness.

### Changed

- **The HRV SWC band is `0.5 · SD(ln rMSSD)` (sample SD), not `0.5 · CV`.** The domain spec
  (§3.7.3 and every restatement of it, `research/00`'s register row included, as a stated
  clarification) is amended in this sprint. The `±0.5·CV` wording in the sprint-004 *Fixed in
  review* entry below is superseded by that amendment and is left as written — it describes the
  poisoning defect as it was understood at the time, and the row it protects is the same either
  way.

### Added — the resting-HRV trend verdict

**`GET /metrics/hrv?from=&to=`** (T085) returns the per-day series the UI charts and the verdict the
engine owes `research/00` §1.6, computed from F004's captures and bucketed into the athlete's local
days.

- **The verdict is one of `hrv_normal`, `hrv_suppressed` or `hrv_unavailable`**, decided against a
  smallest-worthwhile-change band in log space — `mean(ln rMSSD) ± 0.5 · SD(ln rMSSD)` over the
  baseline, floored, with `band.floored` reporting when the floor was used.
- **Baseline**: the 60 local days ending a week before the judged day, established at **14 distinct
  local days**. **Window**: the 7 local days ending on the judged day, judged at **3 distinct local
  days**. One tier owns the baseline — ranked `chest_strap_raw` > `health_snapshot` >
  `health_api_overnight` — and it must also cover the judged week.
- **A silence of more than 21 days resets the era**; a tier last read more than 28 days ago cannot
  own the baseline. `reset_reason` distinguishes `coverage_gap` from `tier_change`.
- **Every excluded reading is reported with the reason it was excluded**, so the verdict is
  reproducible from the response alone (§1.6) rather than from the database.
- **Silence is the free direction.** Anything the rule cannot establish reads `hrv_unavailable`
  rather than `hrv_normal`, because §1.7 forbids up-regulation on weak evidence. Ten review cycles
  found **seven** separate populations where the rule had up-regulated anyway; each is one of the
  entries below.

### Changed in review — cycles 3 through 9

- F005/T093, amended by T094 and T095: the baseline tier must also cover the judged week -- a tier read on >= 14 distinct local days in `[D-66, D-7]` owns the baseline only if it is also read on >= 3 days in `[D-6, D]`; when no such tier covers the week, the >= 14-day tier the athlete was read on last keeps it (T094; T093 had said the densest), so a switched athlete's thin week no longer reverts to the abandoned device, and an empty week begins no reset -- a reset already in force persists through it (T095 corrected "with no reset", which was true only of beginning one). **Every count is in distinct local days** (T095; rules 1-3 counted captures, so one re-taken strap morning handed a genuinely suppressed week to a strap baseline that could not judge it, and 14 captures on 7 days made a tier a candidate the same response reported as not established). `tier_change` is reported only when the new tier sustains the window, differs from the tier the previous 60 days sustained, and the two eras do not interleave over the previous and current windows and the judged week together, **with a density tolerance for isolated captures** (T095): the readings on the wrong side of the era boundary -- the new tier's from the old era's first day to its last reading, the old tier's after the new era's first -- are corroboration when together they are fewer than 14 distinct days and fewer than 3 in the judged week, so one strap capture the week before the switch, one snapshot auto-capture after it, and a two-week strap trial three months earlier no longer silence a genuine switch's reset (judged exactly, each did, for the whole era; a two-week trial abandoned two months ago and a young two-to-three-days-a-week strap habit still never report one, and the same-instant switch-day tie stays interleaved). Abandoning an owning strap for the daily snapshot is reported the day the snapshot first owns the baseline rather than a month later; `reset_on` is the era's true first day and does not slide once it is older than 60 days. Accepted costs, named in F005's Negative Class: the two-to-three-day strap alternates the tier whenever its day count in the sliding judged week crosses 3; a stale trial still inside the window plus three strap days this week is judged on the trial's band ("stale candidacy"), and a stale trial of the new tier that still holds 14 days in the previous window delays the switch's reset until it ages below 14 there; a habit of the other tier dense enough to be a candidate, or three of its captures in the judged week, is use and interleaves, so no reset is reported for those days -- **the report only**: since T098 the baseline is clipped at the era boundary whenever one exists, reported or not, so no *reported* band or verdict moves when the sliding judged week passes over a capture of the other tier (before it, three such captures -- contributing nothing to the week mean -- withdrew the reset, un-clipped the baseline back to the full 60 days and flipped a verdict from suppressed to normal with no new data), and the readings the clip removes are listed `before_reset: tier_change` rather than appearing in neither list; that is the tolerance's *week* half -- its *candidacy* half (T102, decision log D5: kept and priced, no behaviour change) decides whether an era boundary exists at all and hence whether the baseline is clipped, and the count is pooled over both tiers in distinct local days, so the 14th stray day -- which an old-tier capture after the switch, outside the judged week and contributing nothing to the week mean, can supply -- removes the boundary, un-clips the baseline, steps the band and can flip a verdict from suppressed to normal on an unchanged week mean (13 stray days: n 33, `band.lo` 3.6789, suppressed; 14: n 43, `band.lo` 3.4791, normal; 7-day mean 3.4965 on both), an accepted cost now priced in F005's Negative Class and AC 17 and pinned; a cleanly-ended strap trial followed by a thin week reads as a switch until the snapshot covers a week again. The reset clears when the previous 60 days are no longer sustained by the old tier: for a forward switch when the new tier reaches 14 days there (S+80 for a daily device), for the reverse one when the old strap drops below 14 there (T+114). T103 (review cycle 5, G-C5-5): the contract and the schema had also published that a reported `tier_change` never sits beside an unclipped `window`; false once the era's first day is `date-66` or older, when the clip `max(date-66, R)` is a no-op and `window` is byte-identical to `[date-66, date-7]` while `tier_change` is still reported (S+67..S+80 for the daily forward switch above, `reset_on` beneath `window[0]` throughout) -- corrected at both sites in the same words and pinned through the endpoint's rendering; `contracts/check_drift.py` compares implemented endpoints (path, method, 2xx codes, required request shape), not description prose, so it passed throughout and a clean drift check is not a checked contract. T105 (review cycle 6, G-C6-1): T103's replacement gloss over-generalised one clause further, calling that no-op stretch "the last stretch of every report's lifetime"; it is conditional, not universal -- when the old tier's density in `[date-126, date-67]` decays on its own the report ends before `date-66` reaches `R` and every reported day is clipped (reproduced in `build_series`: a snapshot era thinning to every 5th day before a daily strap at R = 2026-05-01 reports `tier_change` on R+20..R+45 with `window[0]` = R throughout, while `date-66` reaches R only at R+66, 21 days after the report goes null; same shape at 6- and 7-day steps). Corrected at both sites in the same words, and both copies are now compared to each other by `test_the_two_copies_of_the_reset_reason_contract_publish_the_same_claims` (G-C6-2), which pins the six load-bearing claims and the two withdrawn universals rather than the paragraph -- until T105 nothing in the tree read this prose except a one-shot `! grep -q` inside each patch task's own acceptance probe. T105 also deleted a vacuous assertion in `test_a_reported_tier_change_sits_beside_the_unclipped_window_once_the_era_is_older_than_it` that no fixture row could make fail (G-C6-3). T106 (review cycle 6, G-C6-4): five documents said the tolerance's week half "decides the report only" and that neither the band nor the verdict moves with it. It is in fact the **first ordering term** in `_era_boundary`'s selection key (`max((_isolated(strays, judged), stray_days, a_end.start_time, first_day), key=(b[0], -b[1], b[2]))`), so it also selects which admitted boundary wins and hence where the baseline is clipped -- pinned by `test_the_era_boundary_prefers_the_one_the_judged_week_is_clear_of`, where a boundary with four stray days beats one with three because the judged week is clear of it. No reported outcome moves with it because an isolated boundary is always a candidate and so is still the one chosen for every series `build_series` can be handed; that reachability, not the rule, is why the simpler reading held, and it is now written down in `research/00` §5.4, spec §3.7.3, the construction reference, F005's Negative Class and AC 17's tolerance clause. T104 had corrected the same claim only at the three sites its own diff touched, leaving the authority contradicting the reference derived from it; no behaviour, test or contract changed. T108 (review cycle 6, G-C5-2, raised in cycle 5 and scheduled once cycle 6 measured its scope; tests only, no behaviour change): the tolerance counts **distinct local days**, and all three sites that say so were undefended -- `_era_boundary`'s candidacy gate (`stray_days = len(_days(strays))`, `hrv_trend.py:1099`) and both halves of `_isolated` (`:986`, `:987`). Each survived the whole F005 suite when regressed to counting captures, because every stray fixture in it seeded exactly one capture per stray day. The population that separates the two readings is F004's own -- an athlete who **re-takes a morning after a bad reading**, so 13 stray days are 14 stray captures -- and under the capture reading the boundary is refused, the pre-switch trial re-enters the band and the athlete crosses D5's priced candidacy cliff by taking one reading twice: on the pinned series, `tier_change` on `D-29` / window `(D-29, D-7)` / n 23 became `null` / the unclipped `baseline_window(D)` / n 30. Three pins now assert values that differ between days and captures at each site, and each kills its mutant (verified in-process at `7103fd7`, against a control mutant that killed 3). Rules 1-3's own day count (`_tier_counts`) was already pinned and is unchanged. T109 (review cycle 6, G-C6-6; docs and tests only, no behaviour change): T105's replacement gloss was itself false. It read report-liveness as "that is, only while the old tier still sustains the previous window [date-126, date-67]", equating the whole of rule 4 with clause (b); (b) is necessary, not sufficient. Reproduced in `build_series` -- a daily snapshot for 200 days to R-1 and a daily chest strap on R..R+10 only, R = 2026-05-01 -- where at D = R+66 the snapshot still holds **60** days in [D-126, D-67], so the old tier sustains and (b) holds, and `reset_reason` is **null** because the strap holds 11 of the 14 days clause (a) needs in the baseline window. The week half lapses independently in the same way: on a daily switch that reports `tier_change` at D = R+66 with an un-clipped window, three old-tier days inside [D-6, D] make it null on that day with (a) and (b) untouched. Both published copies now say liveness is rule 4's three conditions together and name them, in the same words at both sites. The same equivalence had been published a second time in the served copy alone, as the report's lifetime ("`tier_change` until the previous window ... is no longer sustained by the old tier"), where the two-copy oracle could not see it because it compares only the run the two copies share; corrected there too, and both spellings are now in `RESET_REASON_WITHDRAWN`. The reset clearing when the previous 60 days stop being sustained by the old tier (above) is therefore one of three ways the report can end, not the only one. **The oracle had inherited the defect**: `RESET_REASON_CLAIMS` entry 5 transcribed the false sentence in the same pass that wrote it, so the test built in T105 to stop false prose recurring made withdrawing it go red -- an oracle that transcribes prose converts a mistake into an enforced invariant, which is G-C5-7's no-independent-oracle shape applied to prose. All six entries were re-derived against `build_series` rather than against the paragraph, and the series each was checked on are recorded beside the tuple. T110 (review cycle 6, G-C6-7; documentation only, no behaviour, test or contract change): two accepted-cost rows in F005's Negative Class named the wrong error direction against `research/00` §1.7 ("down-regulate freely, up-regulate cautiously"). The cleanly-ended-trial row called `hrv_normal` on the trial's band "the direction §1.7 tolerates" -- it is the direction §1.7 tolerates *least*, since telling Section 6 that readiness is intact lets a planned hard session stand on weak evidence, exactly what `judge`'s own docstring names as forbidden. The stale-candidacy row called a false suppression "the direction §1.7 tolerates least" -- a false suppression is down-regulation, which §1.7 tolerates *freely*. Both corrected, and the same inverted sentence was found and corrected at a third site, IDEA-064. The stale-candidacy row had also priced only one of its two directions: if the July band sits *below* this week's readings, a genuinely suppressed week reads `hrv_normal` for two days -- the forbidden direction, never named in the row at all. It is the reachable one (the week reads normal whenever `mean7 >= mean_July - 0.5*SD_July`, so a stale mean about 0.10 ln low -- roughly 10% of rMSSD over seven weeks -- hides a suppression a full half-width deep, against F005's own documented band steps of 0.20 and 0.68 ln). Both directions are now stated, and **the acceptance of that row is re-opened rather than re-confirmed**: it was accepted in cycle 2 as a false suppression, the free direction, so the reasoning it rests on no longer holds. Left as a user decision with [[IDEA-064]]; nothing an athlete sees changes today. T111 (review cycle 7, G-C7-1 and G-C7-4; documentation and tests only, no behaviour or contract change): the (b)-alone equivalence T109 withdrew was still standing at four live sites, none of them a description string and so none of them visible to `RESET_REASON_WITHDRAWN` -- `tier_change_reset`'s own docstring (re-emitted by T107 two commits before T109 retracted the claim elsewhere), `test_a_reported_tier_change_sits_beside_the_unclipped_window_...`'s docstring ~250 lines below the tuple T109 corrected in that same file, the construction reference's Sustained-tier-change cell and F005's review-cycle-3 clarification. All four qualified: the `S+80` / `T+114` arithmetic is kept and is correct *for the (b) route*, but it bounds the report rather than defining its lifetime. The scan is widened rather than the sites merely patched -- `test_the_withdrawn_reset_reason_phrasings_are_gone_from_every_live_copy` reads the withdrawn tuple, plus a new `RESET_REASON_WITHDRAWN_IDIOMS` for the docstring spellings no contract copy would use, against `hrv_trend.py`, `schemas.py`, `contracts/openapi.yaml`, both HRV trend suites and the two spec documents, **flattening whitespace first**: a line-oriented grep for the sentence returned nothing on `hrv_trend.py` because it wrapped mid-phrase, the false all-clear `sweep-the-claim-not-the-diff` warns about. The F005/T096 bullet above also carried T107's `reset_on` / `window[0]` claim unqualified and now carries the same qualification T107 applied at three other sites. T112 (review cycle 7, G-C7-2; tests and documentation only, no behaviour change): T109's "liveness is rule 4's three conditions together" was published to clients and enforced by nothing but string containment -- if `build_series` regressed so a lapsed clause (a) still reported `tier_change`, every assertion in the two-copy oracle stayed green. T109's own reproduction is now a pin: a daily snapshot for 200 days to `R-1` and a daily strap on `R..R+10` only (`R` = 2026-05-01), read at `D = R+66`, where the strap holds 11 of the 14 days clause (a) needs. It asserts all three facts, not just the null -- that (b) holds (the snapshot holds all 60 days of `[D-126, D-67]`, computed from the fixture's own days), that the week half holds, and that `reset_reason` is null anyway -- with a control three strap days longer that reports `tier_change on R` on the same window and the same judged week, so clause (a)'s day count is the only thing that moved. Verified by perturbation: deleting `tier_change_reset`'s clause (a) gate makes the 11-day strap report `tier_change on 2026-05-01` and turns the pin red, **while the two-copy oracle stays green** -- which is the gap, measured. `RESET_REASON_CLAIMS`' stated authorship is corrected with it: T109 said the entries were "re-derived from `build_series`", the wrong direction for a contract table; they are constrained by `research/00` §5.4 and F005 and were *reproduced* against `build_series`.
- F005/T096: a coverage gap is reported however long the layoff. The leading silence of `[D-66, D]` is now measured from the latest reading known to precede the window -- among the rows read, or, when none was read, the store's earliest reading, one `MIN(start_time)` scalar (`db.earliest_hrv_reading`) read beside the rows without widening the 126-day row read -- so an 87- or 120-day layoff resets at the resumption exactly as a 60-day one does (before, only a layoff whose last pre-gap reading fell inside `[D-126, D-67]` did), and a new athlete's first capture, with no earlier reading of any tier in the store, still resets nothing. Documented, not changed: `coverage_gap` is reported only while the resumption lies inside `[D-66, D]` (67 days), so its `reset_on` never precedes `window[0]` while `tier_change`'s can -- **qualified 2026-09-15 (T111, G-C7-4), as T107's own bullet below already qualifies the same claim at three other sites**: a `coverage_gap`'s `reset_on` *does* precede `window[0]` when a tier-change era boundary clips the window later than the resumption, since T107 made the two clips compose as the later of their first days and left only the report to the gap; and a resumption that was also a device switch is reported as `coverage_gap`, then `tier_change` on the same day, then nothing -- an accepted cost named in F005's Negative Class. F005's demo probe now seeds a five-era two-tier history and asserts the tier rule through the endpoint: `baseline.tier`/`established`/`n`, a strap trial that does not cover the judged week leaving the snapshot's suppression in force, a genuine switch's `tier_change` with its exact `reset_on` (still reported past one isolated old-tier capture), and `points[]` continuity across the flip.
- F005/T107 (**behaviour change**): a coverage gap no longer cancels the tier-change baseline clip. `build_series` asked rule 4 only when no gap reset had fired, so a silence of more than `gap_reset_days` anywhere in `[D-66, D]` meant no era boundary was computed and **nothing was clipped at all** -- the now-sustaining tier's pre-switch readings, which `research/00` §5.4 says are never in the band, re-entered it, and a genuinely suppressed week could read `hrv_normal` on an unchanged 7-day mean (the under-calling direction §1.7 tolerates least, with no threshold to cross: any gap did it). Rule 4 now runs on every request and the two clips compose as the later of their first days, so `baseline.window[0]` is `max(date-66, <the resumption>, <the era's first day>)` and the readings the era clip removes are listed `before_reset: tier_change` beside the gap's `before_reset: coverage_gap`. **What moves for an athlete:** any day whose baseline window holds both a gap resumption and a later device-era boundary now reports a narrower `baseline.window`, a smaller `baseline.n`, a different `band`, and possibly a different `verdict` -- on a reproduced series, `(2026-07-29, 2026-08-31)` / n 25 / `band.lo` 3.4915 / `hrv_normal` became `(2026-08-13, 2026-08-31)` / n 19 / `band.lo` 3.6771 / `hrv_suppressed` with no new data. **What does not move:** the gap keeps precedence over the *report* -- `reset_reason` stays `coverage_gap` and `reset_on` stays the resumption. One published claim is qualified with it: a `coverage_gap`'s `reset_on` **can** now precede `baseline.window[0]`, when the era boundary clips later than the resumption (`schemas.Baseline.reset_on`, the construction reference's Coverage-gap row and F005's Negative Class say so). Every reading is still in exactly one of `series` / `excluded` (`research/00` §1.6). A sixth site carried the same retracted claim as an identity rather than a "never" -- `schemas.Baseline.window`'s "For `coverage_gap` R is reset_on", served to clients through `app.openapi()` and contradicting `Baseline.reset_on` three fields below -- and now says that for `coverage_gap` R is the later of the resumption and any era boundary, so `window[0]` may lie after `reset_on`; `contracts/openapi.yaml`'s window description, which said nothing about `coverage_gap` at all, publishes the same sentence, and the two copies of the **window** contract are now compared claim by claim by the endpoint oracle that until now read only `reset_reason`. The composition is pinned in both directions: gap-earlier (the era boundary clips later) and gap-later (the resumption clips later, where taking the era's first day alone would publish a window claiming 51 days the series does not contain, with the reported `reset_on` inside it).

- F005/T116 (**behaviour change**): `hrv_normal` now requires an established baseline. `judge` consulted `established` only inside the `window_mean < band.lo` arm, so a week whose 7-day mean sat inside or above a band built from **2 to 13** readings reported `hrv_normal` while the same thinness withheld `hrv_suppressed` -- telling Section 6 that readiness is intact on a baseline the same response reported `established: false`, the up-regulating direction `research/00` §1.7 forbids and `judge`'s own docstring already named as forbidden for the cell below the band. The reasoning had been applied to one cell and not its two neighbours, and the suite **ratified** the asymmetry: `test_hrv_trend_band.expected_row` returned `NORMAL` regardless of establishment and `test_a_thin_baseline_with_the_mean_inside_the_band_is_normal` pinned it by name. It was reachable after every **coverage-gap** reset the feature performs -- a coverage gap collapses the baseline deliberately and the athlete then traverses 20 unestablished days -- (*corrected in place 2026-09-18, T142: this read "after **every** reset the feature performs -- a coverage gap **or a tier change** collapses the baseline" until now, which is false of a tier change; a clean source-tier change collapses nothing, `established` stays **true** and `n` merely decays 60 -> 47, so it traverses **zero** unestablished days and never reached this cell -- T138*) and was constructed and run at `da4cdf0` (Pacific/Auckland, D = 2026-09-14): 86 days of daily chest strap at ~50 ms, a 30-day illness layoff, 10 days back at ~40 ms gave `reset_reason=coverage_gap`, `baseline_n=3`, `established=False`, `readings_in_window=7` and `verdict=hrv_normal`, band `lo=3.6798 hi=3.7058`, for an athlete ~20% below his own pre-layoff level. The gate is now symmetric (user decision 2026-09-15, [[IDEA-062]] closed). **What moves for an athlete:** the ~12 days after every **coverage-gap** reset that used to read `hrv_normal` now read `hrv_unavailable` until the fresh baseline reaches 14 distinct local days (*corrected in place 2026-09-18, T142, from "after every coverage-gap or tier-change reset": a tier change begins no fresh baseline, so no day of one waits for one -- T138*); Section 6 reads that and widens its guardrails instead of being told readiness is intact, which is down-regulation on weak evidence -- the direction §1.7 tolerates freely, and the accepted cost of the change, priced in F005's Negative Class under "The verdict". **What does not move:** the band, which is still reported wherever the baseline can build one, established or not, so an unavailable verdict stays reproducible by hand (§1.6); `baseline.n`, `established`, `reset_reason`, `reset_on`, `readings_in_window` and the tier rules are untouched, and no established baseline changes verdict. Eight of the 90 `CONTRACT_TABLE` rows moved -- `{2, 13} baseline days` x `{3, 7} window days` x `{inside, above}`, every row the rule reaches -- and one day of one reset pin: `test_one_new_tier_capture_before_a_genuine_switch_does_not_silence_its_reset`'s `SW+20`, where the reset had just clipped the era to 13 readings, while `SW+21` (14) and `SW+60` (53) are unchanged, which is what shows the change is the establishment gate and not the clip. The `verdict` description is corrected in **both** contract copies (`schemas.HrvTrendResponse.verdict` and `contracts/openapi.yaml`) and they are now compared claim by claim by `test_the_two_copies_of_the_verdict_contract_publish_the_same_claims`, the third such pin after `reset_reason` (T105) and `window` (T107) -- `check_drift.py` compares paths, methods and parameters, never prose, so a correction landed in one copy alone would otherwise pass every gate in the tree. `research/00` §5.4 carries the clarification first, then spec §3.7.3's verdict bullets and anti-mixing paragraph, F005's acceptance criteria (a companion to AC 6, which asked only whether a thin baseline can *suppress*), F005's `### The verdict` subsection and its new cost table, and the construction reference. [[IDEA-064]] is **not** closed by this: the stale-trial route reports `established: true` with `n` 14, so the trial is established, merely old. T118's measurement row is re-scoped rather than restated: its 40,000-trial direction search was run against the pre-T116 rule and its re-run is still pending.
- F005/T117 (**behaviour change**): a stale trial can no longer own a judged week on a seven-week-old band. Rule 1's candidacy gate in `resolve_baseline_tier` counted days alone — `min_baseline_readings` (14) distinct local days in `[D-66, D-7]` — with no recency of any kind, so a two-week chest-strap trial abandoned in July stayed a live candidate for every judged week until its first day aged out of the 60-day window, and the first week that held three strap days handed it the baseline on fidelity. Reproduced on the series kept verbatim as `test_stale_candidacy_the_july_trial_no_longer_owns_the_week_on_the_july_band` (a daily Health Snapshot throughout, a 14-day strap trial ending 2026-07-16, three strap days in the judged week): on 2026-09-06 and 09-07 the response reported `baseline.tier` chest strap, `established: true`, `n` 14 and `hrv_normal` on a band whose every reading was seven weeks old, while **three of that series' fourteen genuinely suppressed days sat inside the judged week**. That is up-regulation on weak evidence, the direction `research/00` §1.7 forbids and `judge`'s own docstring names as forbidden; it is silenced whenever `mean7 >= mean_July - 0.5*SD_July`, so an offset of about 0.10 ln — roughly a tenth of rMSSD over seven weeks, against F005's own documented band steps of 0.20 and 0.68 ln — hid a suppression a full half-width deep. The cost had been accepted in review cycle 2 as a *false suppression*, the free direction; T110 found that cell inverted and the forbidden direction never named, and re-opened the acceptance rather than re-confirming it. Resolved by change on a user decision of 2026-09-15 ([[IDEA-064]] closed): **candidacy now also requires recency**, relative to the other candidates — a tier whose latest `[D-66, D-7]` day falls more than `RECENCY_TOLERANCE_DAYS` (**28**) behind the most recent such day of any candidate is struck from the candidate set before week coverage is consulted. **What moves for an athlete:** on the reproduction series 2026-09-06 moves from `hrv_normal` on the July strap band to **`hrv_suppressed`** on the athlete's own 60-day snapshot band; 09-07 stays `hrv_normal` for the correct reason, only two suppressed days remaining in the week (7-day mean 3.5598 against the snapshot band's `lo` 3.5079); `baseline.tier` no longer flips to the strap on a two-day-old habit and `baseline.window` no longer reaches back to July. **What does not move:** the comparison is between candidates, never against an absolute offset from `D-7`, so a lone candidate is its own reference and is never struck however old it is; `schemas.Thresholds` keeps exactly its six keys, `contracts/openapi.yaml`'s `thresholds` block is unchanged and `contracts/check_drift.py` exits 0 — this is not a contract-shape change, and the constant is deliberately not published. Rule 4's previous-window clause (b) deliberately does **not** carry the condition (measured: applying it there turns `test_the_reverse_transition_resets_the_day_the_snapshot_first_owns_the_baseline` and `test_one_resumption_era_is_reported_coverage_gap_then_tier_change_then_nothing` red), so [[IDEA-064]]'s G12 stale clause-(b) candidate is unchanged. **Why 28:** four judged weeks (4 × `WINDOW_DAYS`), and — the load-bearing half — greater than `GAP_RESET_DAYS` (21), so relative staleness never strikes a tier for a silence shorter than the shortest silence this feature calls a break. That seam is an arithmetic claim about two units and is stated here in one (corrected 2026-09-15, T121, after it was published in a form no test enforced): the recency gate compares two `last_read` **days**, so a day difference of `g` is a silence of `g-1` whole days, while a break is a silence of **more than** 21 days — a day difference of 23 or more. Staleness strikes at `g > tolerance`, so the two rules stop disagreeing exactly at `tolerance >= 22`, which is `tolerance > GAP_RESET_DAYS`; the row that pins it is the one whose day difference is `GAP_RESET_DAYS + 1` = 22, a silence of exactly 21 days, admitted at a tolerance of 22 and struck at 21. The two mechanisms partition rather than race: a wholly silent series is clipped by the coverage gap before candidacy is counted, and this rule acts only where another tier kept the series alive. **The accepted cost:** a device genuinely resumed after more than 28 days away is not a candidate on the day it resumes — an athlete putting the strap back on after a five-week holiday, with a daily snapshot running throughout, is judged on the snapshot until the strap's own readings carry it back, which they do, because the strap then becomes the most recently read candidate and is its own reference. That is suppression-side conservatism, the direction §1.7 tolerates freely, bounded, and priced in F005's Negative Class; its measured bracket is the N=17 end of the tolerance band, where it becomes a defect. **The rejected form, recorded so it is not re-proposed:** the parameter-free strict comparison (`tier.last_read > other.last_read`) was built and measured on 2026-09-15 and turns five pinned tests red in both error directions — a daily lower-fidelity tier is always read at least as recently as a two-or-three-day-a-week higher-fidelity one, so a strict day-comparison rejects the oscillating strap (4 days behind) and the abandoned July trial (45 days behind) alike, voiding rule 2's fidelity precedence instead of qualifying it. The two populations differ only in magnitude, and a magnitude is a constant. `research/00` §5.4 carries the amendment first, then spec §3.7.3 and §3.7.4, F005's Negative Class row (resolved by change, not re-acceptance), its acceptance criteria and its tier-rule negative class, the construction reference's constants table and rule-1 cell, and the decision log; `spec_outline.md` Section 3 states the band and the window only and names no tier rule, so it is exempt rather than swept. [[IDEA-062]]/T116 does **not** subsume this: the stale trial reports `established: true` with `n` 14 — established, merely old.
- F005/T126 (documentation; **no behaviour change**): T116's accepted cost is **20 days** of `hrv_unavailable` after every **coverage-gap** reset (*corrected in place 2026-09-18, T142, from "after every reset": [[T138]] measured the tier change and found it collapses no baseline -- `established` stays true, `n` decays 60 -> 47 -- so it traverses zero unestablished days; its own silence is 18 days of week coverage, a different mechanism. This entry is corrected rather than left as a dated record because the sentence asserts a claim about **behaviour** in the project's own voice, not a record of what T126 did; the wording it replaced is quoted here, so nothing is erased*), not the "~12" six live sites stated as a duration. The baseline window is `[D-66, D-7]` and `MIN_BASELINE_READINGS` is 14, so a reading on reset day `R` enters the window at `D = R+7` and the fourteenth distinct day `R+13` at `D = R+20`: `established` first becomes true at `R+20` and `R+0 .. R+19` report `hrv_unavailable`. The 12 is a different quantity — the days whose verdict T116 *changed*, `R+8 .. R+19`, since a band needs two readings and `R+0 .. R+7` already read `hrv_unavailable`. Both numbers are true of different things, which is why five review iterations found no contradiction: each audited whether a claim was *enforced*, none whether a number was *true*. Corrected in F005's cost row and acceptance criteria, this file, the decision log, the construction reference, `judge`'s docstring and `test_hrv_trend_band`'s; the sentences scoped to "days that used to read `hrv_normal`" were already right and are unchanged. The duration is now **pinned**, not restated, by `test_hrv_trend_reset.test_the_establishment_delay_after_a_reset_is_twenty_days`, which walks `R+0 .. R+20` and asserts `established` first at `R+20`. **The 2026-09-15 acceptance of that cost was taken against the 12 and is re-opened, not re-confirmed** — a coverage gap needs more than 21 silent days to fire, so the composed quiet is ~3 weeks of no captures then 20 days of `hrv_unavailable`. Awaiting a user decision (F005 decision log, 2026-09-16).
- F005/T125 (**behaviour change**): a returning device is no longer judged on the mornings that predate its return. T117's recency gate strikes a stale candidate on `last_read` measured over the **baseline** window `[D-66, D-7]`, while the verdict's freshness lives in the **judged week** `[D-6, D]`, and nothing required the surviving tier's week readings to be the recent ones — so the gate can evict the tier the athlete is *currently recording on* in favour of one whose week coverage has just run out, and the verdict is then computed from that tier's last few pre-return days. The same shape as T117's original defect, one level over: not a stale *band*, a stale *week*. Reproduced by the critic over 724 device-return geometries and rebuilt independently by the orchestrator (Pacific/Auckland: chest strap daily to 2026-07-31, a 39-day strap silence carried by a daily Health Snapshot to 09-08, the strap resuming 09-09 with four consecutive suppressed mornings). At `D = 2026-09-12` the shipped code reported `baseline.tier` `health_snapshot`, `established: true`, `readings_in_window` **3** — 09-06, 09-07, 09-08 — the athlete's own four mornings all `off_baseline_tier`, and the verdict **`hrv_normal`**: he came back to his strap, recorded four suppressed mornings and was told readiness is intact on a week he did not live. That is up-regulation on weak evidence, the direction `research/00` §1.7 forbids, **36 times** across the 724 geometries, and named nowhere: the Negative Class row, the acceptance criterion and the only fixture all carried the qualifier *"while a daily snapshot ran throughout"* — the sub-population where the cost is benign — so the mirror population, where the carrier stops *because* the athlete went back to the other device, was never constructed (`spec-frame-blindness` exactly). **Resolved by withholding, on a user decision of 2026-09-16 taken on six measured forms and a 2050-geometry sweep:** a candidate struck for staleness whose judged-week readings are all *later* than the resolved tier's means the week is not a fair sample of the tier being judged, so **no verdict is asserted**. The predicate is over the **order of two tiers' judged-week day sets**, not counts — "entirely earlier than the return" is what separates a device return from an abandoned trial picked up for three days, and dropping the order clause while keeping the count reds 5, the July-trial pin among them. `_recency_struck()` is factored out of `resolve_baseline_tier` unchanged so the struck set can be read at the verdict; `build_series` computes `HrvSeries.withheld`; `judge`'s verdict branch gains `not series.withheld`. **What moves for an athlete:** 72 of 2050 swept return geometries go `hrv_normal` → `hrv_unavailable` — per athlete, mornings **3 and 4** back turn silent on top of mornings 5, 6 and 7, already silent for want of week coverage, so **five of his first seven mornings back say nothing, two of them this change's doing**; it stacks additively in front of T116's 20 unestablished days when the return also trips a reset. **What does not move:** the resolved tier and the reported baseline window are identical to the shipped rule on **all 2050** rows, the only verdict change in either direction is `hrv_normal` → `hrv_unavailable`, and `MIN_BASELINE_READINGS`, `MIN_WINDOW_READINGS`, `RECENCY_TOLERANCE_DAYS`, `GAP_RESET_DAYS`, `BASELINE_DAYS`, the band, the gap rule, rules 1-3's selection and the establishment gate are untouched; `schemas.Thresholds` and `contracts/openapi.yaml` keep exactly their six keys, `recency_tolerance_days` stays unpublished, and `check_drift.py` exits 0. **The form that was refused, and why, since it led on the earlier measurement:** form 4 re-admits the struck tier on the same predicate and tells the returning athlete `hrv_suppressed` from his third morning back — cleanest of the six on red counts (4 of 407, all the walk that pins the defect) and moving 0 of the 114 G3 targets. Swept, it closes the same 36 and **creates 54** (`hrv_unavailable` → `hrv_normal` on a band 36-53 days old, median 45) plus 36 more where a surviving `hrv_normal` comes to rest on that band; its reach into mornings 5-7 is one predicate landing safe-side for a suppressed athlete and forbidden-side for a healthy one in exactly equal numbers (54 and 54), and the created population is the *more ordinary* return — the carrier recorded daily right through the layoff, so continuity needs nothing to happen, while a suppressed return needs a discontinuity timed to the device change. Cost on the ordinary athlete and benefit on the unusual one is the reverse of §1.7's asymmetry, so the form whose cost is silence was taken: 36 closed, **0** forbidden-direction geometries created, against 54. Forms 1 and 3 are the same form and both re-break the July trial; form 5a widens `hrv_unavailable` into a genuine device switch with no returning device in it. **The residual, named rather than assumed closed:** mornings **1 and 2** back hold fewer than `MIN_WINDOW_READINGS` on the returning tier, so the verdict there still comes from pre-return readings — and no measured form reaches them, because the guard against false withholds and the constant that hides those rows are the same constant. `research/00` §5.4 carries the amendment first, then spec §3.7.3 (a fourth verdict bullet) and §3.7.4, the construction reference, F005's Negative Class, its cost table and a new `@must` acceptance criterion, and the decision log; `spec_outline.md` Section 3 names no tier rule and no withhold, so it is exempt rather than swept. Pinned by `test_the_device_return_is_walked_morning_by_morning_through_judge` (T127's walk, whose `r = 3`/`r = 4` expectations were authored as the defect and are the four assertions this change moves).
- F005/T123 (measurement; **no behaviour change**, no production logic touched): the direction search G-C7-3's acceptance rested on was re-run against the shipped rule, and **it finds the flip in both halves**. G-C7-3 -- a coverage gap *creates* an era boundary the full capture history refuses -- was accepted on 2026-09-15 not because it is rare (~5% of 30,000 randomized histories, `baseline_n` collapsing as deep as 27 -> 1) but because of its **direction**: a 40,000-trial search for a flip to `hrv_normal` found **0**, so every collapse landed in `hrv_unavailable`, the under-call `research/00` §1.7 tolerates freely. That search was run against a rule that has since moved **four** times -- T116 (`73d6702`), T117 (`eda0412`), T127 (`28992a1`) and T125 (`377534f`) -- and F005's row named only T116. **Half 1, the era-boundary search.** T116 makes the *thin* case structurally safe, so the 0/40,000 result is uninformative about the case that matters: a clip leaving `baseline_n >= 14`, where the clip still moves `band.lo` and a lower `band.lo` is an up-regulating band. Re-run at `377534f` over **30,000** randomized capture histories (26,360 well-formed) against the *same-history* reference the sibling pin names -- the boundary the **full** capture history finds, same gap clip, same resolved tier, so only *which boundary* differs and the judged week and its mean are identical on both sides: **9,230** moved the boundary, **4,466 (16.94%)** of those also held `baseline_n >= 14`, the worst band shift in the up-regulating direction was **0.031367 ln** (`n` 19 -> 14, `lo` 3.380689 -> 3.349322), **702** geometries were flip-reachable, and **5 trials realized the flip on an unchanged week mean** -- shipped `hrv_normal`, the full-history reference `hrv_suppressed`, `baseline_n` 15..20 and established on both sides, none of them constructed. The widest: `coverage_gap on 2026-08-03`, shipped boundary 2026-08-14 against the full history's 2026-07-07, window `(2026-08-14, 2026-08-31)` `n` 18 `lo` 3.698502 against `(2026-08-03, 2026-08-31)` `n` 23 `lo` 3.712394, 7-day mean **3.702183 on both**. **Half 2, tier substitution.** On the flat 2050-row return rectangle T125's withhold closes the population outright -- 180 of 2050 withheld, **0** forbidden flips, the critic's 36 + 54 now reading `hrv_unavailable` instead of `hrv_suppressed`. But T125's rule is an **order**, not a count: every judged-week day of the struck tier must be later than **every** judged-week day of the resolved tier, which holds only if the carrier *stops* on the day the athlete goes back. Add one dimension -- `c` carrier captures kept on the last `c` local days, the athlete who puts the strap back on and **keeps wearing the watch** -- and the withhold fires on **none** of the 2050 rows: **54** forbidden flips at `c = 1`, **72** at `c = 2`, the full **90** at `c >= 3`. Representative (`c = 3`, `s = 32`, `q = 3`, `r = 4`): 7-day mean **3.7108** on the carrier's pre-return mornings against the athlete's own **3.2189**, `baseline_n` 29, `readings_in_window` 5 -- `hrv_normal` on a week he lived as four suppressed strap mornings. **T125 closed the reproduction, not the population**, and this residual is distinct from the mornings-1-and-2 one its docstring names: it survives at every `r`. **Deliberately not pinned and not re-accepted.** Pinning either flip would freeze the behaviour the decision is about, and T123's branch is explicit that up-regulation on weak evidence is a user decision, not a builder's. F005's Negative Class row for G-C7-3 now names T116, T117 and T125 as the reasons the prior measurement was stale and carries the new result in place of "the re-run is still pending"; the T125 cost table gains the carrier-overlap residual; the amendment chain records both. The generator, the denominators and all five witnesses are in `spec/references/T123-direction-search-rerun.md`. Verified: docstring-stripped ASTs of `hrv_trend.py`, `schemas.py` and `main.py` are identical to `377534f`, the five HRV suites are green with no test added, removed or changed, so `SCOPED_SUITE_COLLECTED` is unmoved -- and its value stays where T121's lesson put it, in the pin rather than in a document.
- F005/T129 (**behaviour change**): a coverage gap can no longer **create** an era boundary the athlete's full capture history refuses. `tier_change_reset` was handed `baseline_readings` and `week_readings` derived from the **gap-rebound** `readings`, so every reading in `[D-66, gap_reset_on)` was invisible to `_era_boundary`'s **stray count** as well as to clause (a)'s candidacy count. New-tier readings hidden there would have been strays of every *late* `A_end`, so hiding them shrank the stray term for late boundaries and could admit — or promote over an earlier candidate — a boundary the full history refuses or dates earlier; that `first_day` could fall **after** the resumption, and the composed clip then removed post-resumption readings of the baseline tier from the band as `before_reset: tier_change`, lowering `band.lo`. **Rule 4 now counts its strays over the unclipped population**: every reading of every tier in `[D-66, D]`, gap-clipped or not, together with the previous window. The clip continues to decide which readings enter the *band*; it no longer decides which readings the era rule can *see*. Clause (a) is unchanged and still reads the gap-clipped window — it asks whether the resumption era sustains a baseline of its own — as are `MIN_BASELINE_READINGS`, `MIN_WINDOW_READINGS`, `RECENCY_TOLERANCE_DAYS`, `GAP_RESET_DAYS`, `BASELINE_DAYS`, the band formula, the gap rule's precedence over the *report*, the composition of the two clips as the later first day, rules 1–3, the establishment gate and T125's withhold. **Why this was fixed rather than priced.** G-C7-3 was accepted on 2026-09-15 on a **direction**, not a rate — a 40,000-trial search for a flip to `hrv_normal` found **0**. T123 re-ran that search on 2026-09-16 at `377534f` against the population the shipped rule actually reaches (the old search mostly sampled the thin case, which T116 made structurally unreachable): of **26,360** well-formed randomized histories the clip moved the boundary in **9,230**, **4,466** of those held `baseline_n >= 14`, **702** were flip-reachable and **5** realized `hrv_suppressed → hrv_normal` on an identical 7-day mean with the baseline established on both sides — up-regulation on weak evidence, which `research/00` §1.7 forbids and does not let rarity excuse. **Measured at the fix:** re-run at this HEAD with the same generator and denominators, the flip class is **0 of 26,360** well-formed histories (55,562 trials, seed 20260916) where it was **18** immediately before, and shipped agrees with the full-history reference on the baseline window, `baseline_n` and the verdict on **all 26,360**. The widest witness is pinned end to end by `test_the_unclipped_stray_count_refuses_the_gap_created_era_boundary` (one history, 7-day mean **3.430187 identical on both sides**; `(2026-08-17, 2026-08-31)` `n` 15 `lo` 3.371352 → `hrv_normal` before, `(2026-08-03, 2026-08-31)` `n` 22 `lo` 3.450867 → `hrv_suppressed` now; red-first at `2b5f569` on its first assertion). **One existing assertion moved, and it pinned the removed behaviour:** `test_the_gap_created_boundary_clips_on_tier_days_at_the_resumption` — whose own docstring named "handing rule 4 the *unclipped* population" as a red-making mutation — is now `test_the_gap_created_era_boundary_keeps_on_tier_days_at_the_resumption` and asserts the same-history reference numbers that docstring had already recorded (`n` 22, `band.lo` 3.6805, no `before_reset: tier_change` entry) in place of the priced 18 and 3.6757. The *population dependence itself* stays pinned directly on the rule by `test_the_gap_clip_moves_the_era_boundary_later_than_the_full_history_finds`. No verdict moved anywhere else: T127's three verdict walks are green and assert inside their loops, and T116, T117, T125 and `test_stale_candidacy_the_july_trial_no_longer_owns_the_week_on_the_july_band` are unmoved. The T125 tier-substitution residual T123's half 2 found (a carrier that keeps recording through the return disarms the order clause) is **not** touched by this and remains open. Amended in authority order: `research/00` §5.4, spec §3.7.3/§3.7.4, `spec/references/F005-trend-construction.md`, F005's Negative Class row (G-C7-3 now reads *resolved by change, not re-accepted*) and F005's decision log. `SCOPED_SUITE_COLLECTED` re-measured and updated in `test_hrv_trend_endpoint.py` (one pin added, one renamed); the literal stays in that pin and is deliberately not transcribed here, per T121's lesson. Swept for the retracted claim with `Accepted and named, not fixed`, `under-call only`, `gap-rebound` and `stray count` across the repo and the Shipyard data dir; historical task files and T123's findings document are left as the record.

### Cycle 10 — a field, a withdrawal and two corrections

- F005/T137 (**additive**): `hrv_unavailable` now says **why** it was withheld. `unavailable_reason`
  carries one of six values — `no_tier_sustains_a_trend`, `no_band`, `week_too_thin`,
  `week_not_representative`, `baseline_unestablished`, `day_not_happened` — and is `null` whenever
  the verdict is not `hrv_unavailable`. A reader could previously see *that* the engine was silent
  but not which of six unrelated causes produced the silence, which §1.6 requires to be
  reproducible from the response. T144 then made the biconditional **structural**: constructing a
  verdict that breaks `hrv_unavailable ⇔ unavailable_reason is not None` raises rather than
  serialising.
- F005/T141 (**withdrawal**): T138's composed silence rate is **withdrawn, not re-derived**. Its
  largest term priced an event — an athlete switching device mid-week — that the rule has no way to
  detect at the moment the term assumed. A rate whose dominant term names an undetectable event is
  not a conservative estimate, so it was retracted rather than rescued. The withdrawal is recorded
  in place; nothing about the shipped behaviour changed.
- F005/T145, corrected by T147 (documentation; **no behaviour change**): **the T125/T132 withhold
  residual is four mornings, not two**, and it turns on **capture spacing, not weekly count**. Four
  normative sites said "two"; the closed form is
  `min(WINDOW_DAYS - MIN_WINDOW_READINGS, k3)`. This was the seventh §1.7-forbidden population and
  the first found by varying an axis no measurement in nine cycles had varied — every prior sweep,
  2050 rows included, pinned the return at daily capture. T145's own fix then glossed the formula as
  a weekly capture count, false for half the 4/wk athletes; T147 corrected that and pinned the
  mechanism with a five-density walk. **The behaviour itself is unchanged and stays open** — at
  sub-daily density the withhold changes no verdict, which is IDEA-071's sprint to settle, not a
  patch's.
- F005/T146, T148, T140 (**test and contract gates**): T128's unavailable-cause oracle could not see
  the **published** contract (T140 — `contracts/openapi.yaml` still named four causes, not six), and
  then could not see the `unavailable_reason` **block within** it (T148). Both gaps are closed and
  each closure is proved by a mutant that was green before and reds after. `week_too_thin` is now
  qualified everywhere it appears as a count of **`baseline.tier`** readings in the judged week
  (T146, T148) — readings from any other tier never counted, and three sites had implied otherwise.
- F005/T135, T139, T142, T143 (**acceptance criteria and pins**): three criteria the feature asserted
  in prose but never stated as `@must` were added, four false assertions whose premises do not hold
  of the shipped shape were corrected, and the tier-change walk now pins `unavailable_reason`
  alongside the count it always pinned.

## 2026-09-07 — Sprint 004: Resting-HRV Capture, cycle 2 (declaration amendment)

F004's **Amendment 2026-09-06**. Tier 1 stops inferring that a recording was *meant* as a
measurement and requires the athlete to say so. This supersedes the sprint-003 "Known limitation"
below — **IDEA-010** and **IDEA-007** are resolved, and the hold it placed on the next epic
(*"E003 should not consume `activity_tag` or the HRV tiers until it is resolved"*) is lifted **for
rows written from this release onward, and only for those**. The amendment resolved the *rule*;
nothing rewrote the *rows*. See *No backfill* below for the predicate that identifies the
pre-amendment window and what E003 must do about it.

**F004 is `released` with this entry.** The capture contract is settled and E003-ready. The feature
was held `in-progress` through sprint-003 and `approved` through the first sprint-004 review; both
holds are now lifted. Review verification: 888 tests passing with no failures or skips, the
feature's demo probe green against a real server at the released commit, all 50 acceptance criteria
MET, and the two live defects found during review — a non-finite rMSSD stored as a reading, and a
`nan` intensity field routing a non-capture — fixed and pinned. See *Fixed in review* below.

### Migration required

**`resting_hrv_profile_names` is now a required config field with no default of any kind.**
`AppConfig` sets `extra="forbid"` and validates on load, so **an `api.toml` written before today
fails startup** — a three-key file (`host`, `port`, `data_dir`) will not start the server. The
absence of a default is deliberate: an athlete who uses only Health Snapshot declares that with an
empty list rather than inheriting it.

Two ways to upgrade an existing install:

1. **Add one line to `api.toml`.** If a dedicated watch profile records your captures, name it
   exactly as it appears on the watch (matching is exact and case-sensitive):

   ```toml
   resting_hrv_profile_names = ["HRV Snapshot"]
   ```

   If no activity profile of yours means a resting-HRV capture, say so explicitly — this is a
   declaration, not a default, and Health Snapshot still routes on Tier 2 without it:

   ```toml
   resting_hrv_profile_names = []
   ```

2. **Or set the environment variable**, which overrides the file. Its value is parsed as **JSON**,
   so the brackets and quotes are required:

   ```
   RUNCOACH_RESTING_HRV_PROFILE_NAMES='["HRV Snapshot"]'
   RUNCOACH_RESTING_HRV_PROFILE_NAMES='[]'
   ```

   A bare unquoted value (`RUNCOACH_RESTING_HRV_PROFILE_NAMES=HRV Snapshot`) does **not** parse, and
   today it escapes `serve()` as a raw `pydantic_settings.SettingsError` traceback rather than a
   clean message — tracked as **IDEA-016**.

**`runcoach-api init` now writes the key** (`[]` when `--resting-hrv-profile` is not given; repeat
the flag once per profile name). That is the fresh-install path, not an upgrade path: `init` refuses
to overwrite an existing config without `--force`, and `--force` also rewrites `host`, `port` and
`data_dir`. For an existing install, edit the file.

`runcoach-api serve` names the missing field and prints the literal to paste, so the validation
error *is* the upgrade instruction — without it pydantic reports the bare "Field required", which
names nothing to write.

**Editing `api.toml` requires a server restart.** `db._load_config_cached` is
`@lru_cache(maxsize=1)`, so the config is read once per process.

**No backfill.** Pre-amendment `resting_hrv_check` rows keep `resting_rmssd_ms` null — the computed
value for those rows lives only in `context.provenance.computed_resting_rmssd_ms`. Recovery is
re-ingestion under the declaration rule (see `DELETE /sessions/{id}` below).

**The pre-amendment window, and the query that identifies it.** Nothing rewrote those rows, so an
upgraded database carries readings produced by the inference predicate this amendment exists to
discredit, sitting beside readings produced by the declaration rule with nothing in the data to
tell them apart — except this:

```sql
SELECT * FROM sessions
 WHERE hrv_source_tier IS NOT NULL
   AND resting_rmssd_ms IS NULL     -- no post-amendment writer ran on this row
```

**E003 must exclude this window from the readiness read rather than inherit it.** Every row it
returns predates the amendment: its `hrv_source_tier` is an inference-era verdict, and on Tier 1 its
`activity_tag` is too. They are not remediable — `mapping.py` has never persisted
`sport_profile_name`, so no stored row carries the field the declaration rule needs — so exclusion
is the disposition, not repair. The window empties only as the athlete re-ingests the original
files.

**Training load is the other consumer, and its disposition is the opposite one (2026-09-07).** The
window is a verdict about *HRV provenance*, not about whether the session happened. A cool-down walk
mis-tagged `resting_hrv_check` under the old inference rule is still a real activity, and excluding
it everywhere would leave it permanently absent from rTSS and the PMC — a silent, unbounded loss of
training history, and the second of the two consequences this window creates. So **rTSS must ignore
`activity_tag` on window rows and count them as ordinary sessions**, while readiness excludes them.

The accepted cost is the mirror case: a genuine two-minute resting capture inside the window is also
counted, contributing a small spurious rTSS. That is bounded by its own duration — a 2-minute
non-session is worth very little load — whereas the excluded walk is not bounded at all. The
asymmetry is why the two consumers get different rules rather than one convenient rule.

Outside the window this does not arise: post-amendment `activity_tag` is a *declaration*, so rTSS
can and should trust it and skip declared captures.

**Two terms, and the second one is the whole predicate.** It was confirmed in both directions
against a constructed database rather than taken on faith, and the negative direction is the one
that mattered: *every* post-amendment way a recognised capture can end with no reading — both
declaration routes, all three quality gates, a computed rMSSD of zero, no derivable pair, and each
Tier-2 device-value failure — was driven through the real classifier and persisted, and **none of
them is selected.** Both tiers write `hrv_source_tier` and `resting_rmssd_ms` at the same single
success point past every gate, so no post-amendment row can hold one without the other. No third
term is needed, and each candidate for one was checked and refused. `activity_tag IS NOT NULL`
excludes nothing the tier term does not already exclude — a gated post-amendment capture *is*
tagged — so it would only make the predicate look as though it discriminated on something it does
not. `quality_flags = '[]'` is worse than redundant: `quality_gates.apply` runs *after*
`classify()` and appends `smart_recording`, `gps_degraded` and `cadence_lock` to any session, so a
perfectly good pre-amendment reading recorded under smart recording would drop out of the window
and its inference-era verdict would flow into E003 unexcluded. A bound on
`json_extract(context, '$.ingested_at')` does work, but it needs a per-install release timestamp
and reads a JSON blob rather than a column; the tier/reading pair separates the two eras
structurally and needs no constant. Pinned in both directions by
`test_the_published_window_predicate_selects_the_window_and_nothing_else`.

**It covers both fields the sprint-003 hold named.** The hold named `activity_tag` *and* the HRV
tiers, and the predicate keys only on the tier — which is sufficient here because the pre-amendment
Tier-1 branch wrote `activity_tag = 'resting_hrv_check'` and `hrv_source_tier = 'chest_strap_raw'`
on adjacent lines at one success point (verified against `9465ded`), so no stored row carries the
inference-era tag without the tier. A pre-amendment capture that *failed* a gate was never tagged
at all.

**What the predicate returns, and what it does not.** It returns the pre-amendment **reading** rows
of *both* tiers, because there is no backfill on either: a pre-amendment Tier-2 reading carries
`hrv_source_tier = 'health_snapshot'` and a null `resting_rmssd_ms` exactly as a Tier-1 one carries
`'chest_strap_raw'` and a null. So both `activity_tag` values appear among its rows —
`resting_hrv_check` on Tier 1 and `health_snapshot` on Tier 2 — which is why the paragraph above
says the `hrv_source_tier` is an inference-era verdict *and, on Tier 1, so is the `activity_tag`*:
the Tier-2 tag came from the numeric `sport == 60` identity the amendment never touched, and is
still trustworthy on a row that is nonetheless inside the window. What the predicate does **not**
return is any **post-amendment** row, of either tier, reading or not. *(Corrected 2026-09-07, code
review iteration 3, finding S2: this previously read "the one `activity_tag` this predicate does not
return is `health_snapshot`", which contradicted the paragraph above it and would have told a
consumer that pre-amendment Tier-2 readings sit outside the window and are safe to `ln()`. They are
inside it, and their `resting_rmssd_ms` is null.)*

### Changed

- **Tier 1 no longer infers intent — it requires a declaration.** A resting-HRV route now needs
  either the file's `sport_profile_name` to appear in `resting_hrv_profile_names`, or an
  upload-time override (`resting_capture=true` on the `POST /sessions` form;
  `runcoach ingest --resting-capture`). The two are a disjunction: an override routes even when the
  configured list is empty.
- **The old duration/speed/heart-rate predicate is demoted to a veto set.** The 300 s ceiling, the
  1.0 m/s mean-speed bound and the mandatory `avg_heart_rate <= 100` keep their exact thresholds and
  citations, and keep refusing files — but none of them can *authorise* a route any more. The
  multi-session refusal, Tier 2's `sport == 60` identity and all five quality gates are unchanged.
- **A fresh install therefore derives no Tier-1 readings at all until a profile name is configured**
  (or an upload declares itself). This is the amendment's most surprising consequence, and it is
  intended: before today, Tier 1 routed with no configuration whatsoever.
- **Measured effect across the whole ten-file fixture corpus: exactly two outcomes changed, both in
  the undeclared column.** `strap_hrv_capture.fit` and `strap_hrv_sample_run.fit` no longer route
  Tier 1 without a declaration. The second is the false positive the amendment exists to kill — an
  ordinary run recorded on the `"Run"` profile was being stored as a resting-HRV capture and
  excluded from training load. **Every declared outcome, and every Tier-2 outcome, is unchanged, and
  no quality flag appears or disappears on any fixture.**

### Added

- **`resting_rmssd_ms`** — the resolved session column E003 reads, written on **both** tiers: the
  device value on Tier 2, the system-computed value on Tier 1. `rmssd_precomputed` keeps its
  narrower meaning ("what the device supplied") and stays null on Tier 1. A computed rMSSD of zero
  is gated to `hrv_reading_unavailable` rather than stored as a reading. **The guarantee is scoped
  to rows written from this release onward:** for such a row, a non-null `hrv_source_tier` implies a
  non-null, strictly positive `resting_rmssd_ms`. It does **not** hold across the upgrade — see
  *No backfill* above, which leaves pre-amendment rows with a non-null tier and a null column, so a
  consumer must guard that read or exclude the pre-amendment window rather than assume the column is
  always populated wherever a tier is set.
- **A provenance note for every file examined and refused**, on both sides of the declaration:
  `hrv_undeclared_capture_candidate` when the profile was not configured, and
  `hrv_declared_capture_vetoed` when a configured name was contradicted by a veto. **The note names
  which veto fired**, so a refusal is diagnosable rather than silent. An unhonoured upload-time
  override records its own reason under `hrv_resting_capture_override`.
- **`activity_tag` on a recognised-but-flagged capture**, so a declared capture that yielded no
  number is still excluded from rTSS and the PMC instead of being counted as training load.
- **`DELETE /sessions/{id}`** (204), the recovery path for a mis-ingested capture.
- **`ruff` declared as a dev dependency**, with `line-length = 110` and the default rule set — so
  lint can be run at all. Its first real run reports a 67-violation backlog across 55 of 77 files,
  filed as **IDEA-017** and not fixed here.

### Configure first, then capture again — the undeclared note is prospective

`UNIQUE (source_device, start_time)` makes a re-upload of the same file a **409**, and adding a name
to `resting_hrv_profile_names` **reclassifies nothing already stored**. Acting on an
`hrv_undeclared_capture_candidate` note therefore means *configure the profile, then record a new
capture* — **not** *re-upload this file*. If you do want an already-stored file reclassified, the
sequence is `DELETE /sessions/{id}` and then re-ingest under the new configuration.

### Recommended workflow: a dedicated activity profile

Create a **custom activity profile on the watch** for resting captures (e.g. `"HRV Snapshot"`) and
list that name. It is the only configuration that yields a declaration and raw beats together:
Garmin's built-in Health Snapshot never emits `hrv` messages — `strap_health_snapshot_hrv.fit` was
recorded with `Log HRV` on and carries zero — so a Health Snapshot can only ever reach Tier 2's
device-computed value, which it already does on its numeric `sport == 60` identity without being
listed at all.

**Never list a general-purpose profile such as `"Run"`.** Doing so restores exactly the behaviour
IDEA-010 exists to kill, and it was reproduced against a running server while writing this note:
with `resting_hrv_profile_names = ["Run"]`, `strap_hrv_sample_run.fit` — an ordinary run — is stored
as `activity_tag: resting_hrv_check`, `hrv_source_tier: chest_strap_raw`,
`resting_rmssd_ms: 36.87`, and drops out of training load.

### Also in this release

- Six contract questions raised by the pre-implementation declaration-contract table were ratified
  as **R1–R6** in `spec/references/F004-contract-resolutions.md` — three derived from the feature
  file as the authority, three decided by the athlete on 2026-09-06 — and implemented rather than
  re-litigated task by task. **R4 carries an explicit revisit condition**: if a future fixture shows
  a file carrying `hrv` messages *and* a usable `rmssd_hrv`, its reasoning fails and it must be
  reopened.
- **This is not a clean sweep.** Ten of that table's seventeen findings were deferred rather than
  resolved and go to review for triage; F10 — the reference document's §2 still reads as though the
  demoted predicate authorises a route — was the most likely to mislead a future reader and was
  filed as **IDEA-019**. *That triage has since happened:* **F10 and IDEA-019 are resolved** (see
  *Fixed in review* below); F5, F7, F9 and F11–F16 remain deferred. Also open from this sprint:
  **IDEA-015**, **IDEA-016**, **IDEA-017**, **IDEA-018**, **IDEA-020**, **IDEA-021**, **IDEA-022**
  and **IDEA-023**.

### Fixed in review

- **A non-finite device rMSSD is no longer stored as a reading.** `inf` and `nan` are `float`
  instances, so they passed the "is this a number?" screen and then defeated the *comparison* the
  Tier-2 gate is made of — `inf <= 0` and `nan <= 0` are both `False`. A Health Snapshot whose
  `rmssd_hrv` was non-finite was therefore stored as a full reading with **no quality flag**: `inf`
  went into `resting_rmssd_ms` literally and would poison E003's `ln(rMSSD)` trend and its
  ±0.5·CV SWC band silently, and `nan` was stored by SQLite as `NULL`, manufacturing a row with a
  non-null `hrv_source_tier` and a null `resting_rmssd_ms` — exactly the shape the pre-amendment
  window predicate selects, so a genuine post-amendment reading would have been misfiled as an
  inference-era row and excluded from the readiness read. Non-finite values are now rejected where
  every other unreadable value is, and land on the no-reading row with `hrv_reading_unavailable`
  like any other unusable device value.
- **A `nan` intensity field no longer routes a file as a resting-HRV capture.** The same screen
  closed a second, sharper hole on the *veto set*. `_intensity_signal` normalises
  `total_timer_time`, `total_distance` and `avg_heart_rate` through the same helper, and every
  comparison against a `nan` is `False` — so a `nan` silently defeated **the one arm it appeared
  in**, and the file's remaining arms were innocently satisfied. One corrupt field is therefore
  enough: a `nan` `total_distance` left the stillness ratio declining while a genuine 58 bpm
  cleared the ceiling, and a `nan` `avg_heart_rate` left the ceiling declining while a genuine
  100 m over 240 s was honestly still. Either way every veto passed and the file routed as a full
  `chest_strap_raw` reading with `activity_tag = resting_hrv_check` and an **empty**
  `quality_flags`. That is this feature's headline failure mode — a non-capture routing — reached
  through the one arm that exists to tell rest from a stationary maximal effort. Non-finite values
  now veto under the reading convention's *structurally impossible* class, alongside a negative
  value on an unsigned field.
- **The same hole existed on Tier 1 and is closed with it.** `_numeric` is not on that path: a
  Tier-1 value comes from `rmssd.resting_rmssd` over the beat stream, and its gate is the identical
  `<= 0` comparison, so `inf` and `nan` cleared it there too. One non-finite `rr_ms` propagates
  through the sum and poisons the whole capture rather than just its own pair, and the artefact
  filter does not catch it: `rr_reconstruction._out_of_band` flags an `inf` but returns `False` for
  a `nan`, because every comparison against a NaN is false, so a NaN beat was never judged an
  artefact upstream. A non-finite beat is now **non-contributing**, exactly as a null beat already
  was, so the surrounding beats still yield a reading instead of the capture being discarded for
  one bad value. Together these two restore the guarantee this release publishes for
  `resting_rmssd_ms` — **always > 0 when set** — on *both* tiers; until now it held on neither.
- **Normative-text corrections**, each of which contradicted a sibling passage rather than the
  code: the window predicate returns pre-amendment reading rows of **both** tiers (the paragraph
  above previously said it never returns `health_snapshot`, contradicting itself 30 lines earlier);
  F004's Data Model and the pipeline-wiring pin scoped their remaining unqualified restatements of
  the `resting_rmssd_ms` invariant; the feature file's "there is no delete or reclassify route"
  clause corrected to name `DELETE /sessions/{id}`, which this same sprint shipped (**IDEA-025**
  closed); `F004-detection-and-quality-rules.md` §2 restated with the declaration as the routing
  term and the 2026-09-05 conditions as the veto set, with a two-axis contract table (**IDEA-019**
  and Finding 10 closed); and §2's claim that the zero-`avg_heart_rate` case is unhandled corrected
  — it is closed by the stated `session.summary` convention in the same document.

## 2026-09-06 — Sprint 003: Resting-HRV Capture

### Added
- **F004 — Resting-HRV Capture** *(functionally complete; see Known limitation below before building on it)*: a resting-HRV reading is now recognised as a **reading** rather than logged as a training session, with its rMSSD stored alongside the tier it came from. Two tiers, ordered highest-fidelity-first per §2.4.5:
  - **Tier 1 `chest_strap_raw`** — a chest-strap resting capture carrying beat-to-beat `hrv` messages. The rMSSD is computed by the system using **strict pairwise adjacency over the artefact-flagged series**: a successive difference contributes only when neither of its two beats is flagged. Excising flagged beats and differencing the compacted list is a *different and wrong* statistic — it manufactures a difference between beats that were never adjacent (74.98 ms correct vs 76.43 ms wrong on the reference series). `rmssd_precomputed` stays null, because the device supplied no value.
  - **Tier 2 `health_snapshot`** — a Garmin Health Snapshot's device-computed `rmssd_hrv`. Requires **both** a capability signal (`rmssd_hrv` present) and an identity signal (`raw_sport_value == 60`); capability alone never routes, so firmware attaching an rMSSD to a long run cannot feed in-run wrist PPG into the readiness trend.
  - Tier 1 outranks Tier 2 on a capture carrying both, and the unused device value is preserved in provenance rather than discarded.
  - **Quality gates**: a capture under 120 s, below 0.80 surviving beats, with no beat stream, or yielding no derivable statistic is stored with the appropriate flag (`hrv_capture_too_short`, `hrv_capture_low_quality`, `hrv_capture_no_beats`, `hrv_reading_unavailable`) and no reading — never a `0`/`-1` sentinel.
  - **`activity_tag`** is written on both tiers, which is what lets E003 exclude two-minute non-sessions from rTSS and the PMC.
  - A **quarantined vendor field can never become an HRV input** — enforced as a checkable negative invariant that reconciles the classification module's actual field reads (recovered from its AST) against the quarantine registry, so a future read must be declared or the suite fails.

### Changed
- **FIT ingest is now bounded by three ceilings, all enforced during decode** rather than after the message list is materialised: 100,000 `record` messages, 500,000 data messages of any name, and 150,000 RR beats. The previous record-only bound left the `hrv` carrier — the one this feature consumes — unbounded: a ~200 KB upload of packed `hrv` messages passed every guard and drove an O(n²) burst detector for roughly 42 minutes. The 413 response now names which ceiling overflowed. The beat ceiling is a volume backstop sized so no plausible activity is refused (~18 hours at the corpus's 2.3 beats/sec), not a CPU budget.
- **`runcoach-api --help` prints usage and exits** instead of silently starting a server; `runcoach-api foo` exits 2. Dispatch is via argparse subparsers, with `init`'s own flags forwarded verbatim.
- **`runcoach-cli` test helpers consolidated** into a package `conftest.py`, removing three copies of `_install_mock_client` and four of `isolated_config_path`.
- Property-based test suites added for RR burst detection, the recording-interval classifier, and `derive_session_id` — each demonstrated to fail against deliberately broken implementations rather than merely passing.

### Known limitation *(superseded 2026-09-06 by Sprint 004 — kept for the record)*

> **Both limitations below are resolved by the Sprint 004 declaration amendment at the top of this
> file.** IDEA-010 is closed by requiring an explicit declaration; IDEA-007 by the `resting_rmssd_ms`
> column. **The E003 hold stated here is lifted for rows written from Sprint 004 onward, and stands
> for every row written before it.** The amendment resolved the rule; it rewrote no rows, so a
> session stored under the old predicate still carries the `activity_tag` and `hrv_source_tier` that
> predicate produced. On those rows the hold's own words continue to apply verbatim: **E003 must not
> consume `activity_tag` or the HRV tiers.** They are identified by the *No backfill* predicate at
> the top of this file — `hrv_source_tier IS NOT NULL AND resting_rmssd_ms IS NULL` — and E003's
> **readiness read** must exclude them explicitly. **Training load takes the opposite disposition**
> (Decision Log, 2026-09-07): rTSS and the PMC ignore `activity_tag` on these rows and count them as
> ordinary sessions, because the window is a verdict about HRV *provenance*, not about whether the
> session happened. Nothing remediates them: re-adjudication is impossible (no stored row
> carries `sport_profile_name`), and the corpus-rebuild decision stands, so the window empties only
> by re-ingestion. The text is left standing because it is the argument for *why* the amendment
> exists, because the migration note above is only legible against it, and now because the hold it
> states is still live for part of the table.

- **F004's Tier-1 discriminator cannot yet distinguish a deliberate resting capture from any short, easy activity.** The predicate asks whether a file is short and low-intensity; it does not ask whether the athlete *intended* it as a measurement. A separately-recorded cool-down walk, an aborted run, or a stretching block is therefore recorded as a resting-HRV reading with an rMSSD computed from a standing beat stream — and is simultaneously excluded from training load. Both failures are silent. This is a gap in the specification rather than a defect in the code, tracked as **IDEA-010**, and F004 deliberately remains `in-progress`: **E003 should not consume `activity_tag` or the HRV tiers until it is resolved.**
- The system-computed Tier-1 rMSSD has no session column and lives in `context.provenance` (**IDEA-007**). E003's natural query against `rmssd_precomputed` returns null for every Tier-1 capture, so a column is needed before the readiness trend is built.

## 2026-09-04 — Sprint 002: FIT File Ingestion

### Added
- **F003 — FIT File Ingestion**: parses a Garmin FIT file into a trustworthy, vendor-neutral canonical record — flagging quality issues (RR artefact bursts, GPS/altitude degradation, smart-recording gaps, wrist-PPG HR gating) instead of hiding them, and keeping vendor black-box inferences (VO2max, Training Status, Body Battery, etc.) quarantined out of the decision path. Rejects oversized, corrupt, non-FIT, and duplicate uploads. Unblocks E003–E010 (derived metrics through loop closure), which build on this canonical output.

### Changed
- **F003 / T032 — `session_id` is now deterministic**: derived as a truncated SHA-256 over `(source_device, start_time)` — the same tuple the `UNIQUE (source_device, start_time)` constraint dedups on — instead of a random UUID. Re-ingesting the same activity into a rebuilt database now reproduces the same `session_id` (spec §2.2.1, "stable per activity"). The DB-level UNIQUE constraint is unchanged and remains the concurrent-upload race guard.

### Migration required
- **A database created before this change holds random-UUID `session_id`s.** Those rows still read back correctly by their stored id, but they will never match the id a re-ingest of the same FIT file now derives, so they cannot be re-identified from the corpus. **Rebuild the database from the FIT corpus** (delete `<data_dir>/runcoach.db` and re-ingest) to move existing sessions onto derived ids. No automatic conversion is provided: the pre-change ids are not recoverable from anything but the row itself, and no downstream consumer (E009 decision log, E010 state model) exists yet to be broken by the rebuild. See F003's Decision Log for the rationale.

## 2026-09-01 — Sprint 001: Delivery Architecture Scaffold

### Added
- **F001 — Backend API Scaffold**: FastAPI backend (`runcoach-api`) with a `GET /health` endpoint, explicit TOML configuration (no silent defaults), a `runcoach-api init` command, and clean non-zero-exit error handling for missing/invalid/corrupt config and port-already-in-use conditions.
- **F002 — CLI Scaffold**: Typer CLI (`runcoach-cli`) with `runcoach init`/`runcoach status`, talking to the backend API over HTTP, with defensive parsing of the API's response and clean error handling for an unreachable API, non-2xx responses, and malformed response bodies.

Both packages live as a `uv` workspace (`runcoach-api/`, `runcoach-cli/`), single-athlete/local-first, no auth. This establishes the delivery architecture every future domain feature (data ingestion, derived metrics, plan generation, adaptation, conversational interface) builds on top of.
