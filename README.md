# retsaf-nur

## Commands

Every command the `runcoach` CLI registers (`runcoach --help` and `runcoach <command> --help` give
the options):

- `runcoach init` writes the API URL to the local config file.
- `runcoach status` shows whether the API is running and its version.
- `runcoach state` shows threshold pace, the endurance exponent, critical speed, running economy and
  durability.
- `runcoach paces` shows today's training pace for each workout type and the race they rest on.
- `runcoach ingest <file>` uploads one FIT file.
- `runcoach sessions` lists the stored sessions.
- `runcoach resting-hr` prints the stored daily resting heart rate rows.
- `runcoach buildups` prints each training build-up.
- `runcoach import <zip or folder>` imports a Garmin export; `runcoach import-status` shows an
  import's status and report.
- `runcoach profile show|set` shows or sets the athlete profile and HR anchors;
  `runcoach profile history add|list|remove` keeps dated HR settings.
- `runcoach loads recompute` recomputes the saved load of every running session.
- `runcoach sync` fetches new runs, Health Snapshots and overnight HRV nights from Garmin Connect,
  reads race tags, and re-sends runcoach workouts whose paces moved; `runcoach sync tags`,
  `runcoach sync laps`, `runcoach sync login` and `runcoach sync logout`.
- `runcoach goal` shows the goal race and its projected finish; `runcoach goal set|course|preview`.
- `runcoach course` lists the stored courses; `runcoach course add` adds one from a GPX file or a run.
- `runcoach episodes add|list|edit|delete|suggest` keeps breakdown episodes.
- `runcoach response` shows the steady-stretch response weeks; `runcoach response fill` fills the
  summaries.
- `runcoach workout send <tempo|vo2max> --date YYYY-MM-DD` puts a workout with today's paces on the
  Garmin calendar after you answer y; `runcoach workout list` shows what runcoach sent;
  `runcoach workout remove <date>` takes runcoach's own workout off that day.
- `runcoach ready` asks five how-you-feel questions, reads HRV, resting HR and recent hard sessions,
  and judges today GREEN, AMBER or RED; on amber or red it offers to soften or remove runcoach's own
  workout for today after you answer y.
