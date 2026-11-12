# FIT fixture provenance

One row per `*.fit` file in this directory and its subdirectories, saying what each file really is.
The files of `monitoring/` have their own table, under "All-day files" below; every other file is in
the table under "Rows". File names are
historical and are not evidence: read the row, never the name. The rows under "Rows" were confirmed by the user
on 2026-10-04 and come from the decoded files (F014 reference `spec/references/F014-fixture-provenance.md`,
section 1, in the Shipyard data dir).

`tests/test_fixture_provenance.py` keeps the table honest. It fails and names the file when a
fixture has no row, when a row names a missing file, when `kind` or `run proof` is outside its set,
when `kind`, `mode` or `run proof` differs from the copy of the reference rows the test keeps, and
when `positions`, `devices` or `mode` disagrees with the decoded file. For `mode` the decoded file
gives the recording interval, the step that more than half of the record steps share (a file
with no such majority reads `variable steps`, which no row uses, so it fails), and the length of
each pause (a record gap over 5 s, or over the step plus 5 s in a stepped file, between a timer
stop and a timer start; such a gap with no timer pair fails); the word `pause` is not checked.

A new fixture is stripped of position values with `tests/support/strip_fit_positions.py` before it
is committed, unless the user rules otherwise; the test enforces it, failing any file with
positions that is not on its allow-list of the seven files committed with them.

`nights/` holds the watch's overnight HRV_STATUS files (`file_id.type` 68) from the athlete's
account export, byte copies under names that claim nothing about the athlete. They are wellness
files: one `hrv_status_summary`, one `hrv_value` per 5-minute value, no `record` and no `session`,
so the activity census modules, which glob this directory without descending, never see them. The
stripper was run over each and found no position value. Dates in the notes are local (Vancouver).

`monitoring/` holds trimmed copies of the watch's all-day files (`file_id.type` `monitoring_b`, 32)
from the athlete's account export, under names that claim nothing about the athlete. An all-day
file holds minute-by-minute health data that no test needs, so these are trimmed copies holding
only `file_id`, `monitoring_info` and `monitoring_hr_data` messages, the three kinds a daily
resting heart rate is read from. Inside those messages a copy holds a value only in the ten
fields the feature reads: `type`, `manufacturer`, `product`, `serial_number` and `time_created`
of `file_id`; `timestamp` and `local_timestamp` of `monitoring_info`; `timestamp`,
`resting_heart_rate` and `current_day_resting_heart_rate` of `monitoring_hr_data`. Every other
field the watch wrote in a kept message is still defined and carries its base type's no-value
marker, so it decodes as no value. `tests/support/trim_fit_monitoring.py` makes each copy, and the
originals stay outside the repository. A new all-day fixture is made the same way: trimmed with
that script, never copied whole. The copies have no `record` and no `session`, so the notes, mode,
devices and positions columns do not apply to them and none may be cited as evidence about a run;
the activity census modules never see them. `tests/test_monitoring_fixtures.py` keeps the
directory and its table honest: it fails and names the file when the directory holds anything but
the fourteen named files, when a file does not decode strictly or holds a message outside the
three kinds, when its counts of the three kinds change, when a field outside the ten holds a
value (it names the kind and the field, never the value), when a read field holds none or the
one pinned as holding none holds a value, when a file has no row or two, and when a row's source
or watch disagrees with the reference's table or the decoded file.

## Columns

- **file**: the fixture's path under this directory without `.fit` (`nights/night_recent` for a
  file in `nights/`).
- **kind**: one of `real run`, `real walk`, `HRV capture`, `health snapshot`,
  `real night (wellness FIT)`, `real all-day file (trimmed)`. The last is the kind of every file
  in `monitoring/` and of no other file.
- **notes**: qualifiers, including where a name misleads.
- **mode**: the recording interval as the watch wrote it, and any pause; `no records` for a file
  with no `record` message (a wellness file).
- **devices**: the creator (from `file_id`), then after the semicolon each ANT+ sensor in
  `device_info` whose manufacturer is known, or `none`. The watch's internal entries (products
  3709, 3799, gnss, the sensor hub) are left out.
- **positions**: `yes` when any position value is present. A position value is any field named
  `*_lat`/`*_long` in any message, or lap fields 27-30 (the lap bounding box, which fitdecode
  leaves unnamed).
- **run proof**: one of `yes`, `walk only`, `no`. It says whether a spec, reference, docstring or
  test docstring may cite the file as evidence of behaviour on real running data. `yes` means a real
  run; `walk only` means it may be cited for walking only; `no` means it is a capture or a snapshot,
  which may be cited for what it is and never as a run. The learnings rule
  `.claude/rules/learnings/cite-only-real-activity-fixtures-as-proof.md` reads this column.

## Rows

| file | kind | notes | mode | devices | positions | run proof |
|---|---|---|---|---|---|---|
| sample_run | real run | | 1 Hz | FR945 LTE; HRM-Pro Plus | yes | yes |
| dev_fields_run | real run | | 1 Hz | FR955; Polar HR strap, Stryd | yes | yes |
| wrist_ppg_run | real run | HR from the chest strap (user, 2026-10-04); the name is historical | 1 Hz, 81 s and 11 s pauses | FR945 LTE; HRM-Pro Plus | yes | yes |
| strap_run_hrv | real run | strap HRV | 1 Hz, 229 s pause | FR945 LTE; HRM-Pro Plus | yes | yes |
| hilly_run_8k_fr945 | real run | was `Hilly_Smart_Recorded_run.fit`; Smart selected, watch wrote 1 Hz; positions stripped | 1 Hz, 82 s pause | FR945 LTE; HRM-Pro Plus | no | yes |
| hilly_long_run_17k_fr945 | real run | was `Hilly_Smart_Recorded_Run_2.fit`; Smart selected, watch wrote 1 Hz; positions stripped | 1 Hz | FR945 LTE; Dynastream OEM axh01 HR | no | yes |
| strap_cool_down_walk | real walk | Run profile | 1 Hz | FR945 LTE; HRM-Pro Plus | yes | walk only |
| strap_hrv_sample_run | HRV capture | resting, recorded on the Run profile; 0 cadence throughout; its 108 m is GPS acquisition while still | 1 Hz | FR945 LTE; HRM-Pro Plus, Garmin product 21 | yes | no |
| strap_hrv_capture | HRV capture | HRV Snapshot profile | 6 s steps | FR945 LTE; HRM-Pro Plus, Garmin product 21 | no | no |
| wrist_ppg_hrv_snapshot | HRV capture | HRV Snapshot profile, wrist | 6 s steps | FR945 LTE; none | yes | no |
| strap_health_snapshot | health snapshot | | 1 Hz | FR945 LTE; HRM-Pro Plus | no | no |
| strap_health_snapshot_hrv | health snapshot | | 1 Hz | FR945 LTE; HRM-Pro Plus, Garmin product 21 | no | no |
| sample_health_snapshot | health snapshot | | 1 Hz | FR945 LTE; none | no | no |
| nights/night_recent | real night (wellness FIT) | 2026-10-10, average 43.0, 57 values | no records | FR945 LTE; none | no | no |
| nights/night_short | real night (wellness FIT) | 2024-05-31, average 57.0, 39 values (3.2 h); a short night | no records | FR945 LTE; none | no | no |
| nights/night_midnight_no_average | real night (wellness FIT) | 2023-03-07 00:03, no average, no values; a midnight file | no records | FR945 LTE; none | no | no |
| nights/night_lone_morning_no_average | real night (wellness FIT) | 2023-04-07 05:16, no average, no values; a lone morning | no records | FR945 LTE; none | no | no |
| nights/night_resummary_earlier | real night (wellness FIT) | 2024-01-01 06:52, average 39.0, 106 values; the earlier summary of the re-summary pair | no records | FR945 LTE; none | no | no |
| nights/night_resummary_later | real night (wellness FIT) | 2024-01-01 07:30, average 39.0, 104 values, same series start 06:03:39Z; the later summary of the re-summary pair | no records | FR945 LTE; none | no | no |
| nights/night_before_snapshot | real night (wellness FIT) | 2026-09-01 05:10, average 48.0, 81 values; summarised 59 s before `sample_health_snapshot` started, the same morning | no records | FR945 LTE; none | no | no |

## All-day files

The trimmed copies in `monitoring/`. Their columns:

- **file**: the fixture's path under this directory without `.fit`.
- **kind**: `real all-day file (trimmed)` in every row.
- **source**: where the original sits in the athlete's account export, as `PartN <entry number>`:
  the upload archive part and the number in the entry's name. The entry's full name is never
  written, here or anywhere in the repository.
- **watch**: the product the file's `file_id` names. `hrm_pro_plus` is a chest strap.
- **shows**: what the file is in the corpus for. A pair such as `51 / 51` is the day's own resting
  heart rate and Garmin's 7-day figure, in bpm, and a date is the watch's local day. `settled`
  means the file holds the day's closing reading, which the watch stamps at its own next midnight;
  `not final` means it holds daytime readings only.

| file | kind | source | watch | shows |
|---|---|---|---|---|
| monitoring/rhr_fr235_settled | real all-day file (trimmed) | Part5 95657619589 | fr235 | FR235 day settled (2021-06-14, 51 / 51) |
| monitoring/rhr_fr235_daytime | real all-day file (trimmed) | Part5 95572082669 | fr235 | the same day, daytime only (not final 53 / 51) |
| monitoring/rhr_fr945_settled | real all-day file (trimmed) | Part8 492061311906 | fr945_lte | FR945 day settled (2026-10-09, 50 / 48) |
| monitoring/rhr_two_watches_fr945 | real all-day file (trimmed) | Part5 167470404495 | fr945_lte | 2022-12-25, `fr945_lte` settled 56 / 59 |
| monitoring/rhr_two_watches_fr235 | real all-day file (trimmed) | Part5 167470428839 | fr235 | 2022-12-25, `fr235` settled 66 / 60 |
| monitoring/rhr_fr235_daytime_only | real all-day file (trimmed) | Part5 168561307202 | fr235 | 2023-01-02 `fr235` not final 60 / 60 |
| monitoring/rhr_fr945_same_day_settled | real all-day file (trimmed) | Part5 168601503990 | fr945_lte | 2023-01-02 `fr945_lte` settled 49 / 53 |
| monitoring/rhr_two_closings_first | real all-day file (trimmed) | Part7 333556165937 | fr945_lte | 2025-05-15 settled 52 / 49 |
| monitoring/rhr_two_closings_second | real all-day file (trimmed) | Part7 333710842157 | fr945_lte | 2025-05-15 settled 50 / 49, and 2025-05-16 not final 53 / 49 |
| monitoring/rhr_zone_change | real all-day file (trimmed) | Part5 103198971126 | fr235 | zone change inside the file before the closing reading (2021-08-20, 63 / 55) |
| monitoring/rhr_odd_clock | real all-day file (trimmed) | Part4 31305200057 | fr235 | clock out of step, settled (2019-03-07, 44 / 50) |
| monitoring/rhr_no_day_value | real all-day file (trimmed) | Part4 5491076426 | vivo_active | `vivo_active` messages with no day's-own value (no usable reading) |
| monitoring/rhr_last_day_not_final | real all-day file (trimmed) | Part8 492115413427 | fr945_lte | the export's last day, not final (2026-10-10, 52 / 48) |
| monitoring/rhr_strap_no_reading | real all-day file (trimmed) | Part7 364015024560 | hrm_pro_plus | `hrm_pro_plus`, no resting-HR message |
