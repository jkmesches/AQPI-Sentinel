<!-- prose-check: mode=tech-informal -->
# Radar Echo Check

A radar can keep sending files on time and still see nothing. The arrival checks (LB2) and the image quality checks (L4) both pass then, because its files are new and its pictures valid. The `layer3.echo.*` checks look for that fault. They ask if an X-band radar shows echo where two other radars both show rain.

The checks are on trial. They record what they would have said, and they alert nobody until a radar is named in `SENTINEL_NO_ECHO_ALERT_RADARS`. The trial has no end date.

## Rule

The check runs at 5-minute intervals for each of the five X-bands. It takes three pictures whose scans lie within 5 minutes of each other: the radar's own, the C-band's, and KMUX's. They are reduced to 1 km cells around the radar.

1. Keep the cells in the radar's usual view. That view leaves out blocked ground and clutter.
2. Of those, keep the cells where the C-band and KMUX both show 20 dBZ or more. KMUX may be one cell off, since rain moves between scans.
3. With fewer than 200 cells left, the radar can't be judged.
4. Otherwise, take the share of those cells where the radar has echo. A cell has echo when at least 10% of it is painted, because a radar that sees nothing can still paint stray specks.
5. Under 5% is silent, and anything else is seeing.

The C-band alone is not enough. It sometimes paints 20 dBZ in dry weather, and on 2026-11-27 it did so over a healthy radar for hours. KMUX showed no rain there.

## Alarm

An alarm opens after 60 minutes of silence, counted from the first silent scan. A silent reading after the first adds the time since the one before it, up to 5 minutes, which keeps time that nobody watched out of the count. With pictures 5 minutes apart, that takes 13 silent readings. A reading that can't be judged neither counts nor resets the hour, one seeing reading resets it, and so does a gap of more than 2 hours.

The radar's own check then waits for one more silent reading before it warns. Radars that fell silent at the same time reach the hour within a few minutes of each other, and the wait lets the check see that before it blames one of them. An alarm can also stay open through weeks of dry weather. When rain returns and the radar is still silent, the check warns after another 60 minutes of silence.

It closes after two seeing readings in a row. It also closes after three pictures in a row where the radar has echo in 200 or more cells outside its clutter, in any weather, because the rain is often over by the time a radar comes back. If a radar comes back in dry weather there may be nothing to see, and the open alarm then says it is waiting for rain to confirm.

A radar whose files have stopped, or whose newest picture is over 20 minutes old, is not judged, since that fault belongs to the arrival checks. If two or more radars fall silent within an hour of each other, `layer3.echo.fleet` raises one alarm that points at the processing they share, and the radars' own checks hold back. That alarm can only open while one of the silent radars may alert, and it closes when none of them may.

After a restart, a radar is not judged until its stored state has been read from the database, because an alarm may be open there. If a check fails with an unexpected error, it logs the error and returns a skip that opens and closes no alarm.

## Results on Trial

A check on trial always returns `skip` with the reason `echo_on_trial`, which opens and closes no alarm. The payload holds what it found:

| Field | Meaning |
|---|---|
| `would_return` | the status it would have returned: `pass`, `warn` or `skip` |
| `verdict` | this run's reading: `silent`, `seeing` or `unjudged` |
| `verdict_at_100_cells` | the same with a limit of 100 cells, for comparison only |
| `rain_cells`, `echo_pct` | cells where both witnesses show rain, and the share where the radar has echo |
| `cband_rain_cells`, `kmux_rain_cells` | rain in the radar's view by each witness alone |
| `alarm` | whether an alarm would be open, and for `layer3.echo.fleet`, whether two radars are silent together |
| `silent_with` | the radars that fell silent together with this one |
| `silent` | on `layer3.echo.fleet` only, the radars that fell silent together |
| `scans` | the scan times of the three pictures |
| `state` | what the check takes up again after a restart |
| `internal_error` | the type of an unexpected error, on a run that failed |

This query gives the judged hours, the lowest share, the alarm hours, and the failed runs for each radar, with a row for the group check (`echo-fleet`).

```sql
SELECT target,
       round(count(DISTINCT payload->'scans')
             FILTER (WHERE payload->>'verdict' IN ('silent', 'seeing')) / 12.0, 1) AS judged_h,
       min((payload->>'echo_pct')::numeric)
           FILTER (WHERE payload->>'verdict' = 'seeing') AS lowest_seeing_pct,
       round(count(*) FILTER (WHERE payload->>'alarm' = 'true') / 12.0, 1) AS alarm_h,
       count(payload->>'internal_error') AS failed_runs
  FROM check_runs
 WHERE check_id LIKE 'layer3.echo.%'
 GROUP BY target ORDER BY target;
```

A judged set of pictures counts once and stands for 5 minutes, since the check judges the same set again when no newer one has arrived. An alarm hour is 12 runs with the alarm open. Those hours include dry weather, because an alarm stays open until the radar shows echo again.

### Rows Past the Retention Window

The query sees only the rows still in the database. With `SENTINEL_DB_RETENTION_DAYS` set to 60, a trial that lasts a winter loses its first weeks from the result. The retention sweep moves older rows to `check_runs/check_runs_FROM_TO.csv.gz` in the cold store and deletes none before the export is verified, so they can be read back.

1. Make a table for them, apart from the live one: `CREATE TABLE echo_history (LIKE check_runs);`
2. Load the echo rows of each exported file:

    ```bash
    gunzip < check_runs_FROM_TO.csv.gz \
      | docker exec -i sentinel-postgres psql -U sentinel -d sentinel \
          -c "COPY echo_history (id, check_id, target, stage, status, started_at,
                                 finished_at, summary, payload, artifacts)
              FROM STDIN WITH (FORMAT csv, HEADER true)
              WHERE check_id LIKE 'layer3.echo.%'"
    ```

3. Run the query above with `FROM (SELECT * FROM check_runs UNION ALL SELECT * FROM echo_history) AS runs` in place of `FROM check_runs`.
4. Drop the table with `DROP TABLE echo_history;`.

Saving the query's result once a month also works, and it needs no import. Add a condition on `started_at` for the month, and the saved hours can then be added up.

The rows count as skips in the dashboard's Backend Processing and radar totals, so those totals stay below full while the trial lasts. The daily report leaves these checks out, and its run totals don't count them. A retroactive reprocess leaves their rows as they are.

## Ending the Trial

Name the radars that may alert, and restart the backend:

```
SENTINEL_NO_ECHO_ALERT_RADARS=XSWR,XEBY
```

A name that has no echo check is logged at startup and ignored. An alarm that is already open for a named radar notifies once the rain confirms it again, which takes another hour of silence if the last silent reading is more than 2 hours old. The checks alert with a `warn`, which some deployments route to a silent policy. Before naming a radar, add a route for `layer3.echo` checks with the people who should hear about it, since none is set up by default.

Taking a radar's name out puts it back on trial. An alarm that was open then stays open, because a check on trial closes none. Acknowledge it first, which stops its notifications.

## Usual View

`backend/no_echo/views.json` holds each radar's usual view, its clutter, and the radar positions it was learned with. It was learned from about 45,000 pictures between May and December 2026. A cell is in the view when the radar had echo there in at least half of the pictures where the C-band showed rain.

Learn it again when a radar moves, its scan angles change, or its plotter does:

```bash
python scripts/learn_echo_views.py FRAMES \
    --outages backend/no_echo/outages.json --out backend/no_echo/views.json
```

`FRAMES` is a folder of published reflectivity pictures under their own names, covering at least one rainy month. Add any known outage to `backend/no_echo/outages.json` first. An outage that is left in teaches the map that the radar can't see that ground, and the check then stops judging it there.

Days when the C-band alone paints rain do the same harm, because the script takes the C-band's word for where it rained. The archive it learns from has no KMUX pictures to check that against. Leave the pictures of those days out of `FRAMES`. In 2026 they are July 11, August 24, September 11, September 20, and November 27. With them included, XEBY's view shrinks from 2,768 cells to about 2,300. Compare the cell counts the script prints with the last ones before replacing the file, and look for such days if a view has shrunk.

## Cost

The X-band and C-band pictures come from the image quality checks, which have read them already. The one new read is KMUX's newest picture, at most once in 4 minutes, with one listing of its day folder (two in the first hour of a UTC day).

Reducing a C-band picture for all five radars takes about 40 ms, and an X-band picture takes 10 ms. The first C-band picture after a start takes 0.4 s and 52 MB while the pixel positions are worked out. About 5 MB of that is kept, and the pictures of the last 40 minutes take another 3 MB as bitmaps.

## Limits

The check can't see a radar that goes silent in dry weather until it rains. The C-band and the NEXRAD sites are witnesses and are not judged. The checks need the mount, because KMUX's pictures exist nowhere else, and they register only on the `aqpi` profile.

A radar that is blind in one sector can close its own alarm. If the rain over the blind sector pauses for three pictures while the radar shows 200 cells of echo elsewhere, the check takes that echo as a recovery. The alarm opens again after another hour of rain there. How much echo a real recovery shows has not been measured, and the trial's record should settle a stricter rule before any radar is named.

The rule was tested on two outages confirmed in the radar data and one seen in the pictures alone, all on two radars. It has not been tested on a real outage of XSCV or XSCW.
