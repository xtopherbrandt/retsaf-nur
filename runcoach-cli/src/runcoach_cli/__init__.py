# The packaged `tzdata` is the only time-zone database this CLI reads, on every platform.
# Python's zoneinfo looks in the directories on its search path (on Linux the system
# database, /usr/share/zoneinfo) before the `tzdata` package, and the system database can be
# older than the package: one that predates British Columbia's permanent UTC-7 gives
# America/Vancouver UTC-8 after 2026-11-01, where the package gives UTC-7. An empty search
# path leaves the package as the only source, as on Windows. This runs at import, before any
# module of the package builds a zone. It covers zones built after the import only: a ZoneInfo
# object built before it keeps whatever data it was read from (clear_cache() drops the cache,
# not objects already held). `astimezone()` with no zone still uses the computer's own clock.
import zoneinfo

zoneinfo.reset_tzpath(to=[])
zoneinfo.ZoneInfo.clear_cache()

__version__ = "0.1.0"
