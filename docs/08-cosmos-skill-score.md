<!-- prose-check: mode=tech-informal -->
# CoSMoS Skill Score

Sentinel scores the CoSMoS water-level forecast against NOAA's tide gauges once a day and keeps the result in Postgres. The numbers match the offline tool `cosmos-skill` (CHILL backend repository, `backend/tools/cosmos-skill`) on the same station files and observations, to within 1 mm.

## Scoring Method

The job scores the cycles of one UTC day. For each cycle it reads `forecast_<YYYYMMDD_HHMM>_his.nc` from `<SENTINEL_BACKEND_ROOT>/realtime/cosmos_archive/his/YYYY/MMDD/`, which the model host's archiver fills. A forecast value is paired with NOAA CO-OPS data at the same minute: the observed water level and the harmonic tide prediction, both in meters on NAVD88, GMT, at 6-minute intervals. The error is forecast minus observed. The tide prediction is scored the same way, as the baseline a forecast must beat.

Per day, Sentinel stores one row with the pooled scores and the scores by lead time (0-4, 4-8, 8-12, 12-16, and 16-21 hours), and one row per gauge. A score has bias, RMSE, the standard deviation of the error, and the 95th percentile of the absolute error, in meters.

The seven gauges are the CO-OPS stations listed in `COSMOS_SKILL_GAUGES` (San Francisco, 9414290, is the first). The other ten `coops_` stations in the station files have no NAVD88 datum at NOAA. A configured gauge that NOAA answers for with no datum gets the status `no_navd88` and no numbers, and its day is `partial`, because the seven gauges are chosen for having NAVD88.

## Schedule

A task checks every 15 minutes whether a day is due. A day is due from 22:00 UTC on the next day, because the last cycle of a day forecasts about 20 hours ahead and its observations must exist by then. The task looks back seven days, so days that passed while Sentinel was down are scored once it is back. What was attempted is in the database, so a restart does not repeat it.

A day that is not `ok` is tried again after 2 hours, and the wait doubles after each try (4, 8, 16, and 32 hours), up to 6 attempts in all. The retries span about 62 hours. If K2 or NOAA is out for longer than that, the day keeps its last status. To score such a day again, delete its row, and the next check scores it if it is in the last seven days:

```sql
DELETE FROM cosmos_skill_days WHERE utc_day = '2026-11-28';
```

A retry replaces a stored result only when it is at least as full, by status (ok, then partial, missing, failed), then pairs, gauges scored, and station files read. Otherwise, it only counts as an attempt. If the database does not take a result within 30 seconds, the attempt is kept in memory, and the day is tried again after the same wait. Rows have these statuses:

| Day status | Meaning |
|---|---|
| `ok` | every gauge got a verdict and every station file was read |
| `partial` | scored, but a gauge failed, had no data, or had under half the observations its forecasts could meet, a station file was unreadable, or fewer than 20 station files were read (see `reason`) |
| `missing` | no station files for the day |
| `failed` | nothing could be scored, for example K2 did not answer or NOAA was down |

A failed or missing day keeps its row with a reason and null scores. It is never stored as zero. A failure in this job is logged and recorded against its day, and it does not touch the checks, the alarm engine, or the API.

## CO-OPS Requests

A day takes 14 requests (water level and predictions at seven gauges), sent one at a time with a 0.5 s pause. A request has a 10 s connect timeout, a 30 s read timeout, and a 60 s limit overall. It is tried up to 3 times, with waits of 2 s and 4 s, for a transport error, HTTP 429, or the usual server errors (500 and 502 to 504). Replies with data, and replies that say the station has no NAVD88 datum, are cached under `<SENTINEL_DATA_DIR>/cosmos_skill/coops/`, so a rerun of a day sends no request. NOAA may still revise the data afterward, and the cached reply stays as it was. Delete a cache file to force a fresh request. A "no data" reply is not cached, because NOAA's gap may fill. For the same reason, the cached replies of a gauge with under half its observations are deleted before the retry. A reply that is compressed or over 5 MB is refused (a normal one is about 40 KB). The container needs outbound HTTPS to `api.tidesandcurrents.noaa.gov`.

## K2 Reads

Listings and file reads run in short-lived Python processes, one per call (`backend/cosmos_skill/his_child.py`), because a damaged station file can crash the netCDF library, and a hung share can hold a call for good. Sentinel kills a process that runs past 60 s and fails the day with a reason. If the process is stuck in the kernel and survives that, no other one is started until it ends.

A process may use 1 GB of address space and 10 s of CPU time. A real 1 MB file needs about 133 MB and 0.3 s. A file that crashes its process, runs past those limits, is cut short, declares its water level in anything but meters, or has a time axis that starts more than 10 minutes from the cycle in its name is set aside and counted in `cycles_unreadable`, and its day is `partial`.

## API

`GET /api/cosmos/skill?days=14&station=9414290&until=2026-11-28` lists the newest days first, with their gauges. `GET /api/cosmos/skill/2026-11-28` returns one day. Both are read-only and need no login, like the history endpoints. On a deployment without CoSMoS the list returns `{"enabled": false, "days": []}`. All values are in meters.

## Turning It Off

The job runs only where `SENTINEL_BACKEND_ROOT` is set, and the profile runs CoSMoS, the same condition as for the cycle manifest checks. `SENTINEL_COSMOS_SKILL_ENABLED=0` turns it off elsewhere. The tuning constants (hour, look-back, retry limits, timeouts, gauges) are in `backend/config.py` under "The daily CoSMoS skill score".

## Checking Against cosmos-skill

`validation_tests/test_cosmos_skill_job.py` runs the real station files and NOAA replies of two days (cut down to the CO-OPS stations, in `validation_tests/fixtures/cosmos_skill/`) through the whole path and compares with `skill.py`'s numbers. `validation_tests/test_cosmos_skill_parity.py` runs `skill.py` live on the full cached week when `COSMOS_SKILL_TOOL_DIR` names the tool's folder.
