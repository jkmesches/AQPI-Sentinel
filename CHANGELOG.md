# Changelog

All notable changes to AQPI Sentinel are documented here. Format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## Versioning

Sentinel uses `vMAJOR.MINOR.PATCH`:

- **MAJOR** (`vX.0.0`) — **Production release.** Stable, recommended for
  deployment by teams outside the core maintainers. Breaking changes
  bump the major.
- **MINOR** (`v0.X.0`) — **Milestone / feature drop.** New views, new
  check types, new admin surface. Backward-compatible within a major.
- **PATCH** (`v0.0.X`) — **Bug fix / small change.** Copy tweaks, UX
  polish, performance fixes that don't introduce features.

Pre-1.0 the major stays at 0; minor bumps signal feature drops, patch
bumps signal fixes.

GHCR images are tagged correspondingly, **without the leading `v`** —
`docker/metadata-action` strips it. Pushing the git tag `v0.1.0` publishes
`ghcr.io/jkmesches/sentinel-{backend,frontend}:0.1.0` plus floating
`:0.1`, `:0`, and `:latest`. Pulling `:v0.1.0` fails with `manifest
unknown`.

---

## [Unreleased]

## [0.25.0] - 2027-01-02

### Added

- **The map has live cameras.** The new "Cameras" switch marks 34 places around the Bay Area with a small camera, and a click opens the newest picture with its time. 26 of the cameras are USGS's, at rivers, sloughs, and beaches. The other 12 are Caltrans's, at low roads near the shore. The marker is bright for a picture from the last 90 minutes, paler for one from the last day, and gray for an older one or a camera that is down. Four Caltrans cameras play live video in the popup, and a video camera marks them on the map, where the others have a photo camera. An open popup shows a new picture within 30 s of its arrival. Caltrans sends one about every 5 minutes, and USGS every 15 to 60. A Caltrans camera that is down sends a card that says so, and the popup says "camera unavailable" instead. The search box finds them with "camera", "webcam", or "live video", and it finds a single one by its place, its road, a town nearby, its owner, or its id. The pictures go straight from their owners to the browser, so the server needs no new access.
- **Sentinel can save the Caltrans pictures.** Set `SENTINEL_CAMERA_ARCHIVE_ENABLED=1` in the env file to save them in the image archive, about 145 MB a day. Caltrans doesn't keep them, and USGS keeps its own. All are kept for 90 days, and days with a flood alert from the National Weather Service for good. `GET /api/cameras/saved` shows whether it works. See `docs/11-camera-pictures.md`.

### Fixed

- **The pages show CSU's font, Poppins.** The built site left out the font's files, so browsers fell back to another font. A build now fails when a style sheet names a file that isn't there.
- **The search box stays when the left panel is closed.** It used to go away with the panel.

## [0.24.0] - 2027-01-01

### Added

- **Stream gauges are colored by how full their rivers are.** The dot compares the newest reading with the flow USGS measured there on the same day in other years, from brown for much below normal to blue for much above normal. The two outer classes also have a heavy ring. The popup gives the class and the percentile in words, such as "92nd percentile for January 1". The colors refresh while the page is open. Gray gauges have no class, such as canals, reservoirs, and tidal gauges. Freeport on the Sacramento River is tidal and has a color, based on its mean flow over the last 24 hours. The colors need the mounted archive.
- **A gauge's chart shows the forecast of 18 hours ago.** It is a dashed line under the observed flow, so you can see how close that forecast came.
- **A gauge's name appears when the pointer is over its dot.**
- **The map's search box finds lakes, ponds, reservoirs, lagoons, and bays.** It knows 2,503 of them in Northern California. A result shows its watershed and, where it is known, its area, and choosing one moves the map to the water.

### Changed

- **Map playback is smooth.** The page now downloads the whole loop ahead, nearest frame first, and all layers change together. The bar marks the frame that is on the map. It used to run ahead by about 0.65 s at normal speed on a slow line, and with several radars on, frames could appear out of order. While a loop is still downloading it plays at the speed the frames arrive instead of stopping and starting. The strip shades the frames that are downloaded and says when a picture is loading or missing. The phone's map works the same way, and loads the whole loop only while it plays. So does a desktop map without the mounted archive.
- **Composites reach the map sooner.** Where the archive is mounted, the backend reads each new frame before anyone asks for it and keeps a lossless WebP copy, which is about a third smaller. Measuring the activity bars no longer holds up other requests.
- **A loop left playing picks up new frames.** It used to repeat the hour it was started in. Coming back to the tab also refreshes the map at once.
- **The pages say less.** Long explanations on the admin pages, the notification settings, and the timeline are gone or cut to a line. The details are in the docs.
- Dams in the search results always have "Dam" in their names, so a lake and its dam no longer read the same.

### Fixed

- **The groups and devices pages fit a phone.** Their list now sits above the form. Form fields on the admin and notification pages have names that a screen reader can read.
- **The nowcast and the CoSMoS maps show the newest run.** A new run writes its frames under the same names as the last, and Sentinel kept the first copy it saw. Near the present, the map could show a forecast from an older run.
- **A frame always matches its time.** The backend went by the frame's position in the list, which moves as new frames arrive, so a page with an older list could show a picture a few minutes off its label.
- **A composite frame that can't be loaded leaves the map empty.** The last frame used to stay up under the new time. The map asks for the frame again every 10 s, and the strip says "no picture" meanwhile.
- **A hung mount no longer holds up the map's requests.** Frames that are in memory are served from the last list of steps, and the reads of the archive can't use up the threads that other work needs. A frame caught half written is read again after 5 s instead of two minutes.
- **Pinned probes show in an exported map image.** Their rings and readings were left out. A reading too close to the right edge goes to the left of its ring.
- An hour's tooltip on a gauge's chart lists all its values, and an hour without a forecast value no longer flattens the chart.

## [0.23.0] - 2027-01-01

### Added

- **The version number in the footer opens a changelog.** It has short notes on the recent releases for the people who use the pages. The phone's footer has it too, along with a link to the FAQ.
- **`SENTINEL_RADARCA_ENABLED=0` stops reading radarca.** A deployment that mounts the archive can then run without it. The 28 checks that read products, radars, map layers, and streams from radarca are removed, and their open alarms are closed. Three checks remain, for its web server, its public page, and its certificate. The tilt pictures stay, since they come from radar-display. The daily report, the alert emails, the links, and the FAQ follow the setting. The backend won't start with it when the archive isn't mounted. See "Running without radarca" in the deployment profiles page of the docs.

### Changed

- The map's options show only their names, without notes such as "sized by storage" beside them. The help paragraphs in the settings menu are gone too.
- The header no longer names the data source beside the title.
- An alert email names the deployment in its header and footer, and its own data source. It named AQPI and radarca for all of them before.
- **The FAQ is rewritten, and its link is in the footer only.** It is about half as long, and a Sentinel that doesn't read radarca shows answers that leave it out. The docs version is shorter too.
- "Hide RadarCA" on the dashboard and the timeline shows only where Sentinel reads radarca. The thresholds page hides the limits that only radarca's checks use, and the daily report's settings hide the choice of signal. The ready-made silences "All radars" and "All products" then cover the checks of the files.
- The XQPI profile, which never read radarca, follows the same rules. Its FAQ, links, and emails no longer mention radarca, its Radome checks no longer wait for a slow spell of radarca to pass, and open alarms of checks it doesn't run are closed at the next start.
- **"Element size" also sets the size of the map's pins, dots, dam rings, and names.** It changed only the legend, the compass, and the readouts around the map before. City names and road signs follow it too.

### Fixed

- **Choosing a product or a radar no longer waits on radarca where the archive is mounted.** The small activity chart in the time strip asked radarca for the frames that weren't in Sentinel's own archive yet, and the map's request for the same frame waited for that answer. A failed answer also blocked the frame for two minutes.
- Emails and timeline details about composite participation no longer describe radarca's web page or link to it.
- **The links in the daily report open the history of the check their row is based on.** All of them opened radarca's checks, even for a row based on the files.
- The activity chart tries a frame again after a failed read. It used to show the frame as empty until the next restart.
- The map marks a product as not updating where only the files are checked for it.
- The FAQ shows a name with an asterisk in it, such as `LB*`, as written.
- The admin pages fit a phone screen. Their menu wraps, and the daily report's settings no longer scroll sideways and have labels for screen readers.

## [0.22.2] - 2027-01-01

### Fixed

- **Switching the theme no longer takes the overlays off the map.** They disappeared and stayed away until the page was reloaded. The image of a selected radar also comes back now, which it didn't before this either.

## [0.22.1] - 2027-01-01

### Changed

- **The light theme's map has daytime colors.** It has blue water, green parks, and tan land in place of the pale gray. The phone page has it too. The roads are muted so they don't look like radar echoes, and the rivers, dams, gauges, and watersheds are darker to stand out. The dark theme's map is unchanged.
- **The light theme's pages are a soft sand color instead of white.** Text and status colors are darker to keep their contrast.
- **The theme is "Auto" until a viewer picks one.** It follows the light or dark setting of the viewer's system. It was "Dark" before, and a theme that someone has picked stays.

### Fixed

- With "Auto", a change of the system's setting while the page was open switched the map and not the rest of the page.

## [0.22.0] - 2027-01-01

### Added

- **The map has a Hydrology switch for rivers, dams, stream gauges, and watersheds.** It turns all of them on or off, and the separate switches are below it. The marker beside a name shows how the layer looks on the map.
- **Rivers are drawn and named.** Large rivers show first, and smaller creeks appear as the map zooms in. The lines come from the USGS network whose COMIDs the stream gauges use.
- **The map shows 1,032 dams in place of 15 reservoirs.** They come from the National Inventory of Dams, as rings that grow with the storage. A click shows the details, such as the river, the height, and the storage. A wide view shows only the large ones.
- **Search finds rivers, dams, stream gauges, and burn scars, as well as radars and watersheds.** A dam is found by its lake too, and a gauge by its USGS number or COMID. Words can be in any order, so "dry creek russian" picks the Dry Creek in the Russian River's watershed. A creek's entry also says which river it flows into, since many share a name. Choosing a result turns its layer on and opens its popup.
- **About 210 stream gauges show observations, up from about 40.** They come from a new file with readings by USGS station, so two gauges on one river reach no longer share readings. A larger dot marks a gauge that reported in the last day. Canals, reservoirs, and partial releases show their observations where they have them. The `layer1.flow.observed` check watches this file and warns when fewer than 150 gauges have a recent reading.
- The chart of a tidal gauge goes below zero, where the flow runs upstream.
- Watersheds have their names on the map, and so do stream gauges at a close zoom.

### Changed

- **With 3D terrain on, the four CoSMoS products are painted on the ground again.** They show the level and depth of water on the terrain, so they don't belong on the floating sheet, which the other composites keep.
- **"Terrain" and "3D terrain" are one item, "Terrain".** It turns on the shading and the 3D view together. Saved settings and links that had either one still work. A browser that had the flat shading alone opens tilted the first time.
- **The Moment picker shows only when a radar is selected, and lists only the moments the selected radars have.** It is below the radar list now. Selecting a radar without the current moment switches to reflectivity.
- The map's search looks only at the layers the deployment has. On the XQPI profile it also offered watersheds and reservoirs in Northern California.

### Fixed

- Turning on a second map layer while the first was still loading left the first one marked ON and not drawn.

## [0.21.0] - 2027-01-01

### Added

- **The stream gauge charts read the forecast and the observations from the archive.** They came through RadarCA before, which is now asked only where no archive is mounted. Two new checks, `layer1.flow.forecast` and `layer1.flow.observed`, warn when the newest file was written more than 130 minutes ago and fail after 250. The second also warns when fewer than 30 gauges have a recent reading.
- **River gauges without observations show their forecast, and gauges have names.** They used to open a popup with no chart. A popup's title is now the location's common name, with the COMID and the USGS number below it, and the chart gives its unit, m³/s. Gauges on canals, reservoirs, and partial releases don't show a forecast, because it is for the river beside them.
- The gauge list marks the one station on each river reach whose readings are shown. Five others were marked too, so their popups showed another station's readings.

### Fixed

- An image check that reads the archive is no longer skipped while RadarCA is down. It now depends on the archive's own checks, and a slow spell of RadarCA no longer silences its alarm. On the XQPI profile, where these checks depended on nothing, an image check is now skipped while the check of its product or radar fails.

## [0.20.1] - 2026-12-31

### Fixed

- The timeline's "Atmospheric Forecast" and "National Water Model" headings fit on one line instead of being cut off, and its color key wraps on a 320 px wide screen, where the page used to scroll sideways.
- The check of the processed X-band output reports the true age of a stall that began in an earlier month or year. It used to compare the old month and day with today's, so early in a month it could lose the age.

- **The timeline now shows the "CoSMoS · cycle outcome" row, so skipped forecast runs are visible.** That check and the manifest's age share one target, and the page kept only one backend check for each target. The phone's status page dropped it too. Alerts haven't changed.
- **The vitals script no longer shows waiting NFS requests on an idle NFSv4 mount.** It counted the client's own replies to the server as requests without an answer, up to about 250. On an NFSv4 mount the number now covers only a full stall. If only some requests hang, the blocked processes show them. This is version 1.1 of the script, so install it again on each server. Rows already stored keep the old numbers.

## [0.20.0] - 2026-12-30

### Added

- **Servers can push their vital signs to Sentinel.** A server sends its load, memory, disk, NFS, and network readings once a minute to `POST /api/vitals` with its own token. Signed-in users get a Servers page that lists them, and a page per server with up to 90 days of plots, blocked processes, restarts, failed services, and filesystems. The timeline, the alarms, and the rest of the public API show only a number and a general message, such as "Server 4: a disk is filling up". `servers.vitals.<number>` fails after 10 minutes without a message or when a filesystem is 95% full, and warns at 90%, when the server's clock is more than 2 minutes off, and when its filesystems can't be read or its rows can't be stored. Its alarms notify nobody for the first 14 days. One-minute rows are kept for 90 days and 10-minute averages for good, in three new tables that the backend creates when it starts. The feature is off until `SENTINEL_VITALS_SERVERS` names a server. See `docs/10-server-vitals.md`.
- **The script that sends them is in `ops/vitals`.** It runs as an unprivileged systemd service on Python 3.6 or later, with no packages. It never opens a path on a network mount, and it keeps up to 7 days of unsent rows on the server's own disk. `ops/vitals/README.md` has the installation steps.

### Changed

- The menu also marks a link on the pages below it.

## [0.19.2] - 2026-12-30

### Changed

- **Single-elevation reflectivity uses the same scale as the processed scan.** The scripts that draw the X-band tilt images move their range from -30 to 85 dBZ to -35 to 80, and the legend and the hover value follow. A color then means the same 5 dBZ band in both images, and an uncorrected tilt can be compared with the corrected scan by eye. On the old range, the same echo looked 5 dBZ weaker in the tilt. Upgrade right after the scripts change, because a tilt drawn on the old range reads 5 dBZ too low here. The map shows only the last 7 tilts, about 16 minutes, and the old ones clear by themselves. A dashboard tab that was already open needs a reload.

## [0.19.1] - 2026-12-28

### Changed

- **Millimeters for the three radar rain products now show current rain.** The source stopped publishing millimeter images for 15-minute rain, 1-hour rain, and rain rate on 2026-09-30, and the map showed the last ones with a warning. Picking mm or mm/h now shows the current inch image, with the legend and the hover value converted at 25.4 mm to the inch, and the warning is gone. The forecast products still use their own millimeter images. A direct request to `/api/upstream/product_image.png` with `unit=mm` still returns the old images for these three.

### Fixed

- **The legend for the radar rain products had almost no numbers on it.** Its scale is logarithmic, and the numbers were spaced as if it were even, so it read 0, 5, 10, and 20 in with nothing marked below 5. It now has numbers along its whole length, such as 0.1, 0.3, 1, and 3 in.
- **The desktop Timeline forgot its sort order and Live setting.** It saved both, and then wrote the defaults over them at the next visit. It now keeps them for each browser, as the phone's uptime page has since v0.19.0.

## [0.19.0] - 2026-12-27

### Added

- **The daily report counts missing composite files.** A product's percentage mostly says how recent its newest picture was, and a day with missing composites could still read 100%. The report now has a line for the rain-rate composite and one for reflectivity, with the files present, the files missing, and the longest gap on the last finished UTC day. `/api/report/daily` also lists the missing times. The two folders are listed by name once a day, after 02:00 UTC. A listing that fails is tried up to twice more, an hour apart, and without a count the report calls it unknown. The count opens no alarms and doesn't change the percentages. It is off on XQPI and where the main archive isn't mounted. This adds one table, `composite_file_counts`, which the backend creates when it starts.

### Changed

- **The fleet alarm opens after 5 minutes when all of the X-band radars are silent.** `layer2.backend.fleet` waited for its route's hold-down like any other check, which can be long because a partial outage often clears by itself. The check now times unbroken silence across the whole fleet and opens the same alarm at 5 minutes. With a reading every 2 minutes, it opens about 6 minutes after the first one. A partial outage and the single-radar alarms keep their hold-downs, and no routing change is needed. In a replay of the production record from 2026-10-30 to 2026-12-26, three alarms opened 2, 18, and 22 minutes sooner, and none were added.

### Fixed

- **A restart during a fleet outage closed the fleet alarm and opened a second one.** After a restart, `layer2.backend.fleet` and `layer2.xband.fleet` often run before the radar checks have reported, and they return a skip. The alarm engine took that skip for a recovery. The skip now has the reason `awaiting_verdicts`, which leaves an open alarm and its hold-down as they are.
- **An open Timeline could slow the whole dashboard.** The live refresh reloaded the full page every 30 seconds, which is 90 days of runs at the 1-day step, and a query kept running after the browser had given up on it. A few of these could hold all 10 database connections. The refresh now asks for the newest 2 columns, and changing the step or closing the page cancels the query. The Timeline and its CSV report share 2 connections, and their queries stop after 15 and 60 seconds. The phone's uptime page has the same fix. A change to older runs, such as a retroactive reprocess, now shows after a reload.
- **The phone's uptime page cut its column labels to about three letters.** XSCR, XSCV, and XSCW all read "XSC". The labels now show in full, and the header grows to fit the longest one in the tab.
- **The phone's uptime page forgot its settings.** It saved the tab, the step, and the Live setting, and then wrote the defaults over them at the next visit. It now keeps them for each browser. The 1-hour step that a link to a single check opens with isn't saved.

## [0.18.0] - 2026-12-23

### Added

- **A check for radars that send files but see no rain, on trial.** On 2026-12-21 an X-band sent its files on time for 11.6 hours of rain and showed no echo, and all of its checks passed. `layer3.echo.<radar>` now compares each X-band's picture with the C-band's and KMUX's, on the ground that radar normally sees. It calls a radar silent when both witnesses show rain over at least 200 km² and the radar shows echo in under 5% of it, for 60 minutes from the first silent scan, and one more reading must confirm it. `layer3.echo.fleet` reports radars that go silent together, which points at the processing they share. In a replay of May to December 2026, the rule found the three outages that happened in enough rain and raised nothing on a working radar. The checks register only on the `aqpi` profile with a mount, and they add one KMUX picture read in about 5 minutes. They are on trial with no end date: they record what they would have said and alert nobody, until a radar is named in `SENTINEL_NO_ECHO_ALERT_RADARS`. The dashboard and timeline show their rows, and the daily report leaves them out. See `docs/09-radar-no-echo.md`.

## [0.17.1] - 2026-12-22

### Fixed

- **C-band echoes were drawn at 59% of their distance from the radar.** The map placed the C-band frame over 100 km, a range taken from press coverage, while the plotter draws out to the last gate at 170.1 km. The range, frame size, and position now come from the radar's own volume headers. The phone map places frames with the same `frameExtent` as the desktop map. The C-band ring now shows only while its imagery is on, like the NEXRAD rings, because at 170 km it covers the X-band rings.

## [0.17.0] - 2026-12-21

### Added

- **A daily CoSMoS forecast skill score.** From 22:00 UTC each day, Sentinel scores the previous UTC day's CoSMoS cycles against NOAA CO-OPS observations at seven gauges, reading the station files the archiver copies to K2. It stores one row per day and one per gauge (bias, RMSE, error spread, and the 95th percentile of error, with the tide prediction scored as the baseline) in the new `cosmos_skill_days` and `cosmos_skill_gauges` tables, and serves them at `GET /api/cosmos/skill`. The scores match `cosmos-skill` within 1 mm. A day that cannot be scored is stored with a status and reason, never as zeros, and no failure reaches the other checks. It runs only where the cycle manifest checks do, and `SENTINEL_COSMOS_SKILL_ENABLED=0` turns it off. It adds the `netCDF4` dependency. See `docs/08-cosmos-skill-score.md`.
- **`ops/upgrade.sh` upgrades the AQPI and XQPI stacks on one host together.**
  Run from a root-owned copy (`sudo /srv/upgrade.sh`), it first renders both
  stacks from the target revision and stops on a shared name or source tag, a
  missing database or store volume, a bind-mount source that is missing or
  empty, or a disk too full for the new images. It then pulls, dumps both
  databases with root's crontab backup lines, syncs the checkout, recreates
  both stacks at once and waits until every container, HTTP endpoint and
  `layer0.self.disk` check passes. It prunes only after that, and a failure
  prints the commands that return each stack to the compose files and image it
  ran before. `--check` runs the tests alone. `validation_tests/test_upgrade.py`
  runs it against fake `docker`, `sudo`, `crontab`, `curl` and `df`. See
  [Deployment profiles](07-deployment-profiles.md#two-stacks-on-one-host).
- **Sentinel monitors Radome, the data download site, when
  `SENTINEL_RADOME_URL` is set.** Ten `layer0.radome.*` checks read Radome's
  public `/healthz` and its token-gated `/status`. `layer0.radome.reach` also
  reads the certificate's expiry, and `layer0.radome.status` checks the
  document against Radome's JSON Schema contract. A fetch has 20 s to finish,
  and the check fails on a refused token, a redirect, or a compressed or
  oversize body. It also fails a document that breaks the contract, repeats
  a recent one, or sits more than 5 min behind Sentinel's clock. Eight
  component checks carry over Radome's own verdicts, warn on `unknown`, and
  fail a reading as stale once its age when Sentinel received the document
  passes three of its intervals. Unknown
  fields and extra components change no verdict. The checks are exempt from
  the scheduler's DNS-word demotion, since a component's summary is Radome's
  own message. `validation_tests/test_radome_status.py` runs the parser and
  the schema over the contract's examples and 69 broken documents, which adds
  `jsonschema` and `rfc3339-validator` to the requirements, and
  `validation_tests/test_radome_io.py` runs the TLS handshake and the capped
  fetch with its deadline for real. See
  [Environment variables](91-env-vars.md#radome-monitoring).
- **`HttpClient.get_bounded` reads a capped, uncompressed body.** A check whose
  peer must answer briefly can read at most a set number of bytes, streamed
  and never decompressed, without the shared client's retry. Checks can also
  opt out of the scheduler's DNS-word demotion with `dns_summary_demote`.

### Fixed

- **A backup run stopped partway is recorded as failed.** A SIGTERM or SIGHUP during the dump made `ops/backup.sh` record `ok` with detail "completed" and 0 bytes, and leave its `.part`, so `layer0.self.backup` reported a backup 0.0 h old. A run stopped by SIGTERM, SIGHUP, or SIGINT now records `failed` with the signal's name and removes the `.part`. A run holding the lock removes a `.part` and ends a database session left by a run killed outright, and the dump's processes don't inherit the lock, so they can't lock out the next run. `docker inspect` gets 10 s, pg_dump gets `SENTINEL_BACKUP_DUMP_TIMEOUT_S` (default 1800 s), and the checks on the dump folder get 30 s, so a stuck daemon, dump or share ends the run with a reason. A dump that fails or is stopped also has its Postgres session ended, `--check` now checks for `flock` and `pkill`, and pg_dump's errors go to a file beside the dumps that only root can read, in place of a fixed `/tmp` path. `validation_tests/test_backup_signals.sh` runs these cases, a failed or schema-less dump, and each stalled call against stand-ins for `docker` and the file tools, so it needs no Docker.

## [0.16.6] - 2026-11-25

### Added

- **`ops/docker-compose.xqpi.yml` runs an XQPI stack beside an AQPI one.** It
  overrides `ops/docker-compose.ghcr.yml` with the XQPI stack's project,
  container, volume and network names, ports 8001 and 3001, and an `xqpi`
  profile default, so the second stack takes every other setting from the
  base file and gains new ones with each release. `test_compose_parity.py`
  renders both stacks and fails when they share a container, volume, network
  or host port, or when the two backends differ in environment names, mounts
  or user. See [Deployment profiles](07-deployment-profiles.md).

## [0.16.5] - 2026-11-25

### Fixed

- **`SENTINEL_STORAGE_GID` sets the backend's primary group.** It added an
  extra group (compose `group_add`), and an NFS server that looks groups up
  itself ignores a client's extra groups, so the backend still could not write
  the group-owned store folders it was meant for. The compose files now run the
  backend as `1000:${SENTINEL_STORAGE_GID:-1000}`, which leaves a deployment
  without the setting unchanged.
- **`layer0.self.disk` fails a store that refuses new files.** It tested only
  that each store's marker was present, and passed while a share held both
  markers and refused every new folder the backend made. Each run now creates
  and removes a probe file in the archive (while archiving is on) and the cold
  store (while the retention sweep runs), and fails with "NOT WRITABLE" when
  one is refused, with or without a marker.

## [0.16.4] - 2026-11-25

### Fixed

- **The forecast layers show the current model run.** The HRRR forecasts
  (rain rate, total and cumulative precip, temperature) name their frames by
  step and overwrite the same names every run. The map, the latest-frame
  route and the activity strip cached those frames by name and read them from
  the archive by name, so each step kept the first copy Sentinel had seen of
  it. On 2026-11-25 the map served temperature frames from August through
  October, and a rain rate frame with rain in it while radarca's own step was
  blank. These four products are now cached by name and valid time, and are
  no longer read from the archive by name.

## [0.16.3] - 2026-11-25

### Added

- **`ops/backup.sh` can keep a second copy of each dump on a share.**
  `SENTINEL_BACKUP_COPY_DIR` names the folder. Each run copies every local
  dump the folder lacks and checks its SHA-256, and a local dump past
  `SENTINEL_BACKUP_KEEP` is pruned only once the folder holds a checked copy.
  The folder keeps `SENTINEL_BACKUP_COPY_KEEP` dumps (default 14). A share
  that is down, unmounted or stalled never fails the dump, and
  `layer0.self.backup` warns when the copy fails and fails when the newest
  checked copy is 72 h old. Runs without the setting behave as before.
- **`SENTINEL_STORAGE_MARKER` names a file each store must hold.** With the
  archive and cold stores on a share, a share that fails to attach leaves an
  empty local folder that Docker binds in its place. With the setting, the
  backend writes nothing to a store that lacks the file, the retention sweep
  exports and deletes nothing, and `layer0.self.disk` fails with "NOT
  ATTACHED". The check warns when a store's marker test errors or gets no
  answer, and `ops/preflight.sh` warns when a store is a host path and no
  marker is set. Unset, nothing changes.
- **`SENTINEL_STORAGE_GID` adds a group to the backend's user.** The backend
  runs as uid 1000, and store folders on a share may grant write to a group
  instead. The three compose files pass the number to `group_add`, and
  `ops/preflight.sh` refuses a group name, which would stop the container from
  starting. Unset, the user keeps its own group 1000 and nothing changes.

### Changed

- **Dark mode is the default.** A viewer who has not picked a theme now gets
  dark, where the console followed the operating system's setting. A theme
  already picked (Light, Auto or Dark) is kept.

### Fixed

- **A stalled archive or cold share no longer stops the backend.** The
  retention sweep's export did its file work on the event loop, so a stall
  during the 09:00 UTC sweep would have frozen every check and the API. The
  archive's reads and writes held threads that other checks share. Both stores
  now run on a pool of their own, 4 threads with at most 16 calls in flight and
  a time limit on each, and the export streams straight into its gzip file. A
  stalled share costs skipped archive writes and a skipped sweep, and
  `layer0.self.disk` reports it.
- **An archived frame is never left part-written.** Two saves of the same
  frame shared one temporary file, so one could truncate the file the other
  was renaming into place, and later saves then skipped the empty frame for
  good. Each save now writes a file of its own, and a frame whose size is
  wrong is written again.
- **Archive retention keeps a frame seen again while it runs.** The prune
  could delete the row and file of a frame captured between its query and its
  delete, and an unlink that timed out on a stalled share went on to remove
  frames saved after it. The rows are now locked from query to delete, the
  files go in chunks that skip any frame whose row is back, and an unlink
  that times out stops at its next file.
- **The retention sweep waits for a storage slot, and never publishes an
  export late.** The export gave up at once when archive saves held all 16
  of the stores' call slots, which left the rows for another day and could
  repeat every night on a slow share. It now waits up to a minute for a
  slot. An export whose last step timed out could also land in the cold
  store later while its rows stayed in the table, and the next sweep then
  exported them again (`metric_samples` has no key, so a restore would
  double them). That late step now removes its file instead.

## [0.16.2] - 2026-11-25

### Changed

- **The map's cursor readout reads blended and edge pixels of a product
  frame.** The composite paints solid 5 dBZ bands and resamples after, and
  most product frames store their partly transparent edges darkened by
  their alpha, so about half the composite's painted pixels read "not on
  this scale".
  A pixel that mixes two neighboring bands now reads as the span of both
  ("5.0 to 14.9 dBZ"), never a value inside it, and an edge pixel is read
  from the frame's own bytes and divided by its alpha. Every tolerance
  comes from the producer's measured write error, and a pixel that fits
  more than one reading still says "not on this scale". On the same
  frames, the share that reads went from 46% to 75% for composite
  reflectivity and from 27% to 53% for one-hour QPE. No reading of a solid
  pixel changed. (1a0de9b, 9f8459f)
- **The stage strip under the header fits one line on a 1920 px screen.**
  The status dots now separate the stages, and the names are tracked
  tighter at the same 12 px size. With eight stages it stays on one line
  in a window wider than about 1,780 px. The header's overall check count
  ("81 2 W 4 F / 89") is gone, since the strip shows the same counts per
  stage. (fbe94b4)
- **The CoSMoS manifest checks are listed under CoSMoS Data, one row
  each.** The two checks shared one row, named "Cosmos", under "Other".
  They now read "CoSMoS · cycle outcome" and "CoSMoS · cycle manifest
  age", beside the products the model run makes. (3c7dcfd)

### Fixed

- **Text fields, menus and text areas have a visible edge.** Their borders
  measured 1.16 to 1.43:1 against the background, under WCAG's 3:1 for a
  control's boundary, and no border color class in the markup applied,
  due to a CSS layer fault. The fault is fixed, and a new control border
  token meets 3:1 on every surface in both themes. (4f40064)
- **The dashboard's alarm rows no longer overlap.** "CRITICAL" ran into
  the stage name beside it, and the "Backend" stage names were cut off.
  Each column now takes the width of its widest entry. (7862fed)
- **The backend image creates `/data/cold`.** Without it, Docker made a
  new `sentinel_cold` volume owned by root, the backend (uid 1000) could
  not write the retention sweep's exports, and the sweep never removed
  old rows. A deployment whose cold volume is already root-owned still
  needs a one-time `chown 1000:1000` of the volume's folder on the host.
  A bind mount takes the host folder's owner as before. (91bd23c)

## [0.16.1] - 2026-11-24

### Fixed

- **The map's side panel no longer scrolls sideways when a product is
  stale.** A product marked "not updating" made the product menu wider
  than the panel at the 12 px text size. The product and tilt menus now fit
  the panel and cut a long name off inside the box.
- **The dashboard's product list no longer shows empty categories.** A
  category with no products on the deployment is left out, where it had
  read "not exposed upstream" and "no products in this group". A category
  that "hide RadarCA" empties, such as the National Water Model feeds,
  which all read RadarCA, stays listed as "filtered" with the number of
  products the filter hides.

## [0.16.0] - 2026-11-24

### Changed

- **The console wears Colorado State University's colors.** The dark theme
  is a near-black tinted with CSU Green, with CSU Gold as its accent, and the
  light theme is a warm off-white with CSU Green. The site header is a CSU
  Green band with a gold rule in both themes, and the light theme's footer
  is CSU's Oval Green, as on colostate.edu. Passing checks show CSU Green's
  hue lifted to `#39a758`, so it reads on the dark canvas. Every text and
  status color is at least 4.5:1 on the surfaces it sits on, and error and
  info no longer look alike to red-green color-blind readers. The map's
  markers, rings and labels use the same palette. The theme still follows
  the viewer's system setting until they pick one.
- **Text is set in Poppins**, CSU's web face, bundled with the app rather
  than fetched from Google. Numbers, times and IDs stay monospaced.
- **No text is smaller than 12 px.** About 700 sizes from 8 to 11.5 px moved
  to 12 px, including the map's panels, popups and stream-gauge hydrograph.
  Where that crowded, text came out. A radar card keeps its check count in
  its hover title and names only the image-QC detectors that fired ("QC ok"
  when none did), and the Quality rail drops its "Image Quality" label.
- **The desktop pages fit phones, tablets and short windows.** Below
  1024 px the header folds to the name, the UTC clock, the pass count and a
  menu button, and the stage strip folds to one summary row that opens the
  full list. The dashboard, Timeline and History scroll as a page on a short
  screen, where a phone held sideways had squeezed their content to nothing,
  and below 1024 px the dashboard stacks its rails at full height. The
  Timeline's tabs and grain buttons and History's date fields fit a 320 px
  window. Links, buttons and checkboxes near another control are at least
  24 px, except the Timeline grid's 16 px cells, which keep its density.
- **The sign-in button is filled in the accent color**, and the disclosure
  arrows are drawn as SVG. At 12 px the arrow character had rendered as an
  orange emoji.

### Fixed

- **Screen readers get names for what they meet.** Status dots are read,
  each page has a level-one heading, the navigation regions and dashboard
  rails are named, and the mobile Alarms tab reads its alarm count. The
  dashboard rails, History table and FAQ tables take keyboard focus, so a
  keyboard can scroll them. History's date fields and the admin alert,
  email and user forms tie each label to its input. The map's radar rows are
  buttons with a pressed state, and each row's solo button also shows on
  keyboard focus. The map's product and tilt selects are named.
- **Native controls follow the dark theme.** Checkboxes, date pickers and
  scrollbars had stayed white on the dark page.
- **The theme toggle's active option** read 4.3:1 in the header band and
  now reads 5.9:1.

## [0.15.10] - 2026-11-24

### Added

- **Every CoSMoS frame is captured.** Water level, maximum water depth and
  maximum water level join the image checks, so each cycle's frames reach the
  archive, which is the history the CoSMoS explorer page will read. Each
  product capture now records which forecast valid time the frame draws, and
  when the file was published, in `image_observations`. A later cycle that
  republishes a valid time with new bytes adds a row, so both forecasts stay
  findable. Water depth frames archived before this release are filled in
  once, at the first start, from their file names.
- **A record-only trial for new checks.** The three new image checks open
  their alarms as record-only for their first 14 days on a deployment,
  counted from each check's first run, because their thresholds were set for
  other products. Their alarms open and show on the timeline and the
  dashboard but send no email, webhook or push, and one that opens during
  the trial stays quiet until it closes. The trial's start is stored, so a
  restart does not move it.

### Changed

- **Unchanged frames are not read again.** On a deployment that reads
  frames off the archive mount, a product check whose frame file has the
  same name, size and modification time as last run, at the same
  thresholds, repeats its last verdict and says "unchanged since" instead of
  reading the file. A CoSMoS frame changes hourly and these checks run every
  two minutes.

### Fixed

- **The login page works on short screens.** On a phone held sideways the
  Sign In button sat under the footer with no way to scroll to it, and at
  320 px the card was wider than the screen. The card now scrolls and fits
  the width.
- **No page scrolls sideways in a 320 px window.** The footer's links ran to
  376 px; they now wrap.
- **Archive retention deletes rows before files.** A delete that failed used
  to leave rows whose files were already gone. Retention also removes a
  pruned frame's observation rows. Production leaves archive retention off.
- **The FAQ no longer says the daily report lists NEXRAD alarms.** It lists
  no alarms, and none of the record-only checks.

## [0.15.9] - 2026-11-24

### Added

- **"hide NEXRAD" on the Timeline.** Beside "hide RadarCA" in the Timeline
  header, it takes the checks that watch a NEXRAD radar off the grid and out
  of the tab counts, kept per browser like the dashboard's. Both pages now
  hide by the same rule, and the box appears only where the backend flags
  NEXRAD checks.

## [0.15.8] - 2026-11-23

### Added

- **NOAA's archive vouches for a NEXRAD outage.** When a NEXRAD check on LB3
  would fail for want of input (nothing staged, or the radar absent from the
  composite run), Sentinel lists NOAA's public Level II archive for that
  radar. If NOAA has no volume in the last hour either, the radar itself is
  down, and the check reports warn, naming NOAA's newest scan and quoting the
  radar's NWS notice from the last day when there is one. If NOAA's archive
  is current the gap is ours and the check stays fail, as it does when the
  archive cannot be read or returns anything Sentinel cannot account for. A
  composite that is not running stays fail whatever the radar is doing, and a
  notice alone never changes a verdict. After the radar returns, the warn
  holds for 20 minutes from NOAA's first new scan while our feed catches up.
  Every run records how far our newest volume trails NOAA's as
  `behind_noaa_s`, so that hold can be set from a measured distribution
  later.

### Fixed

- **A NEXRAD outage no longer reads as a dead staging tree.** The staging
  check judged the tree's 1 h retention against the newest file's scan time,
  but the tree deletes files by when they were written, minutes later. In
  each outage the last volume outlived its scan-time hour, and the check
  spent about 8 minutes in error saying the tree "is not a live staging
  tree" (KMUX 18:31 to 18:39 and KBBX 20:07 to 20:13 on 2026-11-23). It now
  judges by write time.

### Changed

- **The map legend draws the scale of the imagery on top.** With a radar
  turned on over a composite, the legend now draws the radar's scale, since
  the radar is what shows there, and goes back to the composite's when no
  radar is above it. It follows the same paint order the cursor readout
  reads by.

## [0.15.7] - 2026-11-23

### Added

- **Dashboard filters for RadarCA and NEXRAD checks.** Two checkboxes above
  the rails, "hide RadarCA" and "hide NEXRAD", take the checks whose readings
  come from RadarCA, or that watch a NEXRAD radar, off every rail and out of
  the alarm band. Each is offered only when the deployment has such checks,
  and the choice is kept per browser. The alarm band's header still states
  the true open count and says how many alarms the filters hold back. The
  backend classifies each check (`reads_radarca` and the new `nexrad` on
  `/api/checks`), and a check it has not classified is never hidden.

### Fixed

- **The cursor readout reads a radar drawn over a composite.** With a
  composite on, the readout read only the composite, through the
  composite's scale. A radar turned on after it draws on top, and over that
  radar the chip said nothing where the composite was clear and named the
  composite's value where it was not. The readout now reads the overlays in
  the order the map paints them, each through its own scale, and looks
  through a clear pixel to the layer under it.
- **Forecast accumulation readouts name the band the frame was painted in.**
  The two accumulation ramps were read off radarca's published colorbars,
  whose colors are not the ones the renderer paints, and they read 57 to 62%
  of real frames. A pixel for 3.78 to 4.56 in read as 3 to 10 in. Both
  ramps are now built from the renderer's own colormap and its 68 bands.
  Every pixel in that day's frames reads back exactly, in both units and for
  both the hourly and cumulative products. Values the renderer masks
  (under 0.003 in or 0.075 mm) are not on the scale, and the top band reads
  as "9.22 in or more" because the renderer paints everything past it in that
  color.
- **Narrow bands print two different bounds.** A discrete band now gets as
  many decimals as it needs, up to six, so 0.010 to 0.011 in no longer reads
  "0.01 to 0.01 in". An open band's threshold is printed to a hundredth of
  its width.
- **The deploy compose file mounts the backup directory once.** It listed
  the read-only backup mount twice, which the compose schema rejects and an
  older Docker refuses at `up`.

### Changed

- **Alarms on the NEXRAD radars are recorded and never sent.** The LB3
  composite checks watch KBBX, KDAX and KMUX, and their alarms paged people
  about radars nobody here runs. They still open, escalate and show on the
  dashboard, the timeline and the daily report, but no email, webhook or Web
  Push goes out. Each step that would have sent is logged as `record-only`
  in the alarm's notification history. The admin "send a test" button says
  the same for a route that matches one of these radars. The set is
  `NEXRAD_RADARS` in `config.py`, kept apart from the map's `NEXRAD_SITES`.

## [0.15.6] - 2026-11-23

### Changed

- **NEXRAD range rings show only while their imagery is on.** The three
  200 km rings covered the whole network and buried the X-band rings under
  them. A NEXRAD site's ring now appears when the site is selected for
  imagery and goes away when it is deselected, flat and in 3D. The other
  rings are unchanged.

### Added

- **A setting to hide the NEXRAD sites.** The map's Settings menu has a
  "NEXRAD sites" toggle, per pane and saved with the other map settings.
  Turned off, the sites' pins, rows and preset disappear and any of them
  that were selected are deselected. A link that names a NEXRAD site turns
  them back on, so its imagery never draws without a pin. The NEXRAD mosaic
  under Reference is a separate layer and is unaffected.

## [0.15.5] - 2026-11-23

### Added

- **Two checks read the CoSMoS cycle manifest** that the model driver writes
  after every cycle. `layer1.model.cycle` (CoSMoS · cycle outcome) passes when
  the cycle ran, warns when it skipped on purpose (HRRR short, or the
  warmstart rebuild holding the lock), and fails when it lost or failed to
  publish a forecast. Once the manifest reaches 150 min of age it declines
  to judge, rather than report an old pass. `layer1.model.manifest` (CoSMoS · cycle
  manifest age) warns past 150 min and fails past 240, which is the only
  signal for a driver that died before writing anything. Both are AQPI only
  and need the backend mount.

### Changed

- **A late CoSMoS product warns when the cycle manifest explains it.** The
  four LB1 CoSMoS products used to fail at their limit whatever the cause, so
  the nightly gap after a short t23z HRRR set and a warmstart stand-down
  (184 min on 2026-11-23) went red most nights. Past the limit, a product now
  warns with the manifest's reason when the manifest is under 150 min old,
  names one of the two skips, and the product is under 240 min old. Anything
  else, including an unreadable manifest, stays a fail. On that night's 42
  observed samples the old rule failed 24 times and the new one warns
  instead. A retroactive reprocess keeps the warn where the manifest vouched.

- **An alarm that opened on a warn reopens when its check fails.** An alarm
  keeps the route it opened with, and AQPI routes warns to a silent policy,
  so a warn alarm that worsened to fail never paged. The engine now closes
  it and opens a new alarm on the fail, once the fail itself has lasted the
  route's hold-down. The warn period does not count toward that, so a single
  failed run does not page. This applies to every check, so a failed publish
  after an explained CoSMoS gap still pages.

## [0.15.4] - 2026-11-23

### Fixed

- **The NEXRAD range rings stopped halfway out.** They were drawn at 100 km,
  the ring radarca's own bundle carries, while the NEXRAD frames draw echo
  out to 200 km (200.4 km at the farthest in 39 frames across the three
  sites). The rings are now 200 km, and both the flat ring and the 3D one
  are drawn as circles in Web Mercator to match the frames' placement. A
  ring true to the ground would miss the frame's north and south
  edges by 2.5 km, since a frame placed by its four corners drifts that far
  from true ground at its edge. The NEXRAD preset now frames the whole
  200 km.

## [0.15.3] - 2026-11-23

### Added

- **The NEXRAD sites can be put on the map.** KBBX, KDAX and KMUX are read
  off the mount from the NEXRAD plotter's own tree, the way the X-band frames
  are, and are selectable wherever the deployment has that mount. Their pins
  keep their status colors and become clickable. Each 400 km frame is
  centered on its radar in Web Mercator, because a box centered in latitude
  put the middle of the frame 2.5 km north of the radar. Against the Iowa
  Mesonet mosaic the shipped placement sits within 1.2 km, in no consistent
  direction, where the latitude-centered box sat 2 to 3 km north. The
  frames draw under the network's own radars, and the readout follows the
  same order. The plotter draws reflectivity only, so the sites stay selected
  but undrawn under the other moments. The readout and legend use the X-band
  reflectivity table, which matched every color in 39 frames across the
  three sites. `/api/radars/meta` now says per radar whether its frames can
  be drawn (`scan`) and gives the NEXRAD frame size (`frame_half_m`), and
  carries the sites' Level II positions in place of the rounded ones.

### Changed

- **The radar presets are the profile's name, NEXRAD, all and clear.** The
  first selects the deployment's own radars ("AQPI" or "XQPI"), and the
  NEXRAD preset appears only where those frames can be drawn. The "x-band"
  and "down" presets are gone.

### Fixed

- **The dashboard's alarm band floated mid-page.** It shared a grid with the
  four rails and sat in the row under them, so it rode up and down with the
  tallest rail's content and left empty space below it on a quiet page. The
  rails now take the height the band leaves, and the band sits at the foot
  of the page whatever the rails hold.

- **The XQPI header read "the secondary archive · /projects/xqpi".** The name
  scrub rewrote a tree name written into that string, and no setting could
  change it. The header now puts the deployment's own source label
  (`SENTINEL_SOURCE_LABEL`) in front of the tree's path, as AQPI already did
  in front of radarca. The FAQ's paragraph on source tags read the same
  way and is rewritten.

## [0.15.2] - 2026-11-23

Readouts that match their frames, two timeline filters and unlinked panes.
The X-band and C-band reflectivity readout was wrong by up to 9.5 dBZ
since v0.15.0, because its ramp came from a colorbar the frames are not
painted with. Hovering a tilt now reads radar-display's own tables, and
the RhoHV tilt shows again on deployments that read tilts off the mount.

### Added

- **The timeline can hide every check that reads RadarCA.** "hide RadarCA"
  in the timeline header leaves the backend's own checks and the network
  and self-host probes, and a pair keeps its backend half. The backend
  decides which checks read RadarCA and reports it on `/api/checks` as
  `reads_radarca`, because L4 reads the mount on a deployment that has one
  and RadarCA on one that does not. The choice is remembered per browser.

- **A cell's detail panel can show only failing runs.** "show failing"
  narrows the runs in the bucket to warn, fail and error, and says how many
  of the bucket's runs that leaves.

- **Panes can be unlinked.** With more than one pane open, "unlink panes"
  beside the pane count lets each pane pan and zoom on its own and draw only
  its own cursor. Time and pins stay shared. "link panes" gathers every pane
  on the view of the pane the dock is driving.

- **The X-band and C-band reflectivity readout was wrong by up to 9.5
  dBZ.** Its ramp was read off the published colorbar, 22 linear bins over
  -20 to 80 dBZ. The frames are painted through a BoundaryNorm over -25 to
  75 in 5 dBZ steps with both ends extended, and the colorbar is drawn
  without it. So #04e8e6 read as 12.0 to 16.3 dBZ where it means 5 to 10,
  and the error ran from about 9.5 dBZ at the bottom of the scale to about
  1 at the top. It shipped in v0.15.0 and v0.15.1, on all five X-band
  radars and on the C-band, whose script uses the same norm.

  The ramp now comes from the plotting code, and the ends read as open
  ("below -25.0 dBZ", "75.0 dBZ or more"). A gate-to-pixel check against two
  DROPS volumes agreed with the code. For example, #0300fc sits over gates
  with medians of 16.3 and 16.6 dBZ, inside 15 to 20, where the old ramp
  said 21 to 25.5. A color match cannot catch this kind of error, since
  both readings use the same 22 colors.

- **Three ramp files named a collaborator in a home-directory path.** The
  name scrub matched host names and missed it. The leak check now matches
  collaborators' names as well.

- **The RhoHV tilt showed nothing on any radar.** The mount reader capped a
  moment name at 16 characters, and radar-display names its correlation
  frames `copolarcorrelation`, which is 18. Every request was refused as a
  bad name before it reached the disk. It shipped that way in v0.15.0 and
  v0.15.1, and only on deployments that read tilts off the mount.

- **Hovering a tilt reported nothing.** The tilt overlay never handed its
  frame to the readout, and the legend went on drawing the Chivo scale for
  a frame painted from radar-display's own tables. A tilt now has its own
  held frame and its own three ramps, and the legend names the tilt field.

  The tilt tables differ from Chivo's in more than color. Tilt reflectivity
  is the uncorrected field over -30 to 85 dBZ, velocity runs -35 to 35 m/s
  in 15 bands, and RhoHV is a field the Chivo tree does not publish for the
  X-band radars. The ranges come from the renderer's plotting call, because
  its own colorbar is drawn from other limits and reads 5 dBZ below every
  frame. All 15 radar and moment pairs read back at 100% of painted area
  over 28 frames each.

- **A reused color reads as both of its bands.** The tilt reflectivity table
  paints #646464 for below -25 dBZ and for 5 to 10 dBZ, and the readout
  says "below -25.0 dBZ or 5.0 to 10.0 dBZ" rather than naming the first.
  The end bands read as open ("80.0 dBZ or more"), since the renderer
  paints everything past either limit in the end colors.

- **"100%" slid under the opacity slider's thumb.** A range input keeps its
  intrinsic width in a flex row, so the value label shrank instead. The
  label no longer shrinks, and the slider gives way.

- **NEXRAD was rebuilt on every opacity change and every playback step.**
  The effect that adds the layer read the opacity and the frame time while
  building it, so Svelte re-ran it on both. It now runs only when NEXRAD is
  turned on or off. Every overlay layer also sets `raster-fade-duration` to
  0, as MapLibre advises for an image that is swapped in place. Neither
  change was confirmed against the flicker reported on 2026-11-23, which a
  headless browser did not reproduce.

### Changed

- **A deployment names its own source trees.** The dashboard's source tags
  and labels were hard-coded to the internal archive names, which this
  public repository should not carry. The defaults are now `FS` / "Archive"
  for the main tree and `CB` / "C-band" for the C-band tree. A deployment
  sets its own with `SENTINEL_SOURCE_TAG`, `SENTINEL_SOURCE_LABEL`,
  `SENTINEL_SSCB_SOURCE_TAG` and `SENTINEL_SSCB_SOURCE_LABEL`, which
  `ops/docker-compose.prod.yml` and `ops/docker-compose.ghcr.yml` now pass
  through. A host keeping an older compose file must update it, or the
  variables never reach the container and the role words show.

- **The repository refuses internal names.** A pre-commit and CI check
  rejects added lines shaped like an internal host, address or path, plus
  a gitignored list of names that have no general shape.

- **The CoSMoS products read "Water Depth" and "Max Water Depth" again.**
  v0.15.0 renamed them "Flood Depth", which broke the rule the other
  product labels follow of keeping the publisher's words.

- **The tilt picker's first option reads "Processed scan".** It read
  "Default (RadarCA)", which suggested the imagery came from radarca on a
  deployment that reads the same frames off its own mount.

## [0.15.1] - 2026-11-22

Three things the radar cards got wrong at a width the test deployment
never produces.

### Fixed

- **A card's sparkline was drawn outside the card.** The expander's rows
  gave both the stage label and the 62px trace `shrink-0`, so in a 222px
  card "BACKEND RADAR ARRIVAL" plus a dot, a source tag and the trace needed
  228px and the trace hung 28px past the border the card is wearing.

  The label truncates now and the trace shrinks with the row. The card also
  takes `min-w-0` and `overflow-hidden` as a backstop, because a grid item
  defaults to `min-width: auto` and one child that refuses to shrink widens
  the card past its own track.

  It did not show on the test deployment, where each radar has one check and
  the stage name is short enough to fit. `shoot_dashboard_paired.py` rendered
  it against the AQPI deployment's payload and the screenshot went unmeasured, so the
  harness now expands a card and returns the worst overhang in pixels
  instead of leaving that to the eye.

- **The alarm band goes back to the full width.** An alarm row is a severity
  chip, a stage, an id, the subject, the time it opened, its age, the message
  and an ack control: eight columns wanting about 500px. v0.15.0 moved it
  into the 2/12 rail beside Quality, where it had 310px, and the ack control
  was what gave way.

- **The alarm row's stage ran into its id.** "Connectivity" needs about 70px
  and its column was 51px, so the row read "Connectivi#28200". The column is
  wide enough for the longest stage name and the cell truncates.

## [0.15.0] - 2026-11-22

All eleven slices of the map console plan. The Live page becomes a map
console with measured color ramps, a cursor readout, unit switching, links
that reproduce a view, two panes locked to each other, keyboard control and
a measure tool, and its 3,399-line component is decomposed behind a
28-state structural baseline.

Then two things that cut the external surface and one that rebuilds the
dashboard around what the checks already measure. radar-display turns out to
be a directory on the main archive, the stream-gauge series turn out to be rows of files
there, and the dashboard stops spending its largest panel on a map of nine
green pins.

### Security

- **The frontend image runs Node 24.** It built and ran on `node:20-alpine`,
  and Node 20 is past end of life, so it receives no security fixes at all.
  Both stages of `ops/Dockerfile.frontend` move to `node:24-alpine`, which is
  24.22.3 today. It still runs as the image's built-in `node` user.

  Raised by the homelab session against CVE-2026-111497, the Brotli decoder
  out-of-bounds write. One correction to that framing, because it changes the
  argument rather than the conclusion: the Node advisory of 2026-10-21 lists
  22.x, 24.x and 26.x as affected and says nothing about 20.x, so whether
  Node 20 carries that particular bug is unsettled. End of life is the reason
  that holds on its own. Sentinel's exposure to the CVE is low either way,
  since the only Brotli input an adapter-node server sees here is its own SSR
  `fetch()` to our backend.

### Changed

- **The dashboard is four rails and no map.** The locator was the largest
  element on the page and, on a healthy deployment, the one carrying the
  least: nine green pins restating nine green rows. The console at `/` draws
  the same geography with the imagery on it, so the space goes to the
  readings instead. Site, Radars, Products, and Quality with Alarms beneath
  it. Alarms leave a full-width band at the foot that held one line of text
  and cost every rail its last 36vh.

  Ten checks that reached the page only as counts now have rows. L4 arrived
  as "IMAGE QUALITY 9/9" in the top strip and a 6px dot on six radar rows,
  with everything it measures discarded on the way; L3 arrived as "MAP
  OVERLAYS 1/1" and nothing else. Six of L4's nine targets are radars, so
  their numbers go on the radar cards, and the three mosaics plus the one L3
  row get the Quality rail. All 45 checks on an unmounted deployment, and
  all 84 on a mounted one, now have a row.

  Rails end where their content does. Stretching them to a common height
  left Site and Radars as tall empty boxes, which reads as something failing
  to load rather than as a rail with nothing more to say.

- **Radars are cards.** A row gave each radar one line, and a radar carries
  five readings: the arrival age, its trace, the echo coverage, which
  image-QC detector fired, and how many checks sit behind the verdict. A line
  cannot hold that without truncating, and the old row ended up showing a
  bare sparkline and a dot. Each card lays its readings out in the
  same places, so the column can still be read down and compared. Two
  columns from `xl`; one column stacked six cards past the rail's height at
  1366 and put the last radar behind a scroll.

- **Every rail row carries a number and a cadence.** `readoutMetric` now
  answers for L2 (`primary_age_s`), LB2 (`age_s`) and L4 (`autocorr`), and
  L4 plots `coverage_pct`. The two radar stages spell the age differently,
  and asking for the wrong one is silent. The series comes back empty and
  the cell reads a dash. An age cannot be judged without the cadence either.
  55 minutes is a fault on a 2-minute radar and routine on a 30-minute
  forecast, and a check past its cadence is slow or stuck rather than a
  subject that is stale.

- **The data-source line follows the mount.** `DATA_SOURCE` was the literal
  "radarca.engr.colostate.edu" on the AQPI profile. The AQPI deployment sets
  `SENTINEL_BACKEND_ROOT`, so `fs_products` serves every product manifest,
  every product frame and every X-band moment frame off the main archive, leaving the HTTP
  origin the stream gauges. The navbar and the mobile more-page credited
  radarca for all of it. Both origins are named where both are read, mount
  first; a deployment with no mount keeps the profile's own answer. The
  frontend's three hard-coded pre-paint defaults are blank now, because a
  blank credit says nothing where the wrong hostname says something false.

- **MapView is decomposed into tested modules behind a structural
  baseline.** The component held 3,399 lines and no test of any kind,
  because its logic lived inside a `.svelte` file where no `.mjs` runner
  could reach it. The pure parts came out first (NEXRAD and burn-scar
  geometry, the gauge chart, radar selection, the frame sources and
  playback), the overlays went onto a layer registry that gives each one an
  id, its layers, its sources and its build and prepare steps, and the
  component ended at 2,929 lines with several hundred assertions on code
  that previously had none.

  Each step had to show that nothing user-visible changed, which a
  component with no tests cannot do by argument. `validation_tests/visual/
  capture.py` walks 28 preference states through a `?diag=probe` snapshot
  of the camera, every layer in paint order, its source and its paint
  properties, and `compare.py` diffs two captures. Every refactoring step
  is identical to its predecessor across all 28 states. The one step that
  changed behavior on purpose, the vector overlay paint order, replaces the
  committed baseline in its own commit.

- **The console is the landing page and the dashboard moved to
  `/dashboard`.** The map held the center six columns of a twelve-column
  grid, 786 px wide, while its layer panel alone is 280 px. The controls
  that make it a console rather than a viewer need room that grid never
  had, so it takes the whole viewport. The dashboard's three rails spread
  across the width the map used to occupy, which gives the Products rail
  enough room for full labels and both source columns at once.

  The dashboard keeps a locator map, because a rail of radar ids with no
  map leaves "where is XSCR" unanswered. It draws markers and rings and
  nothing else: no imagery, no picker, no playback. The geometry it shares
  with the console is now in `lib/radarGeo.ts`, pure and palette-free, with
  27 assertions on the longitude correction that a plausible-looking ring
  hides.

- **A radar's pin shows what the filesystem says.** The rule took the worst
  reading across every stage, so radarca could paint a pin red while the
  volumes were landing on disk normally. Its own status endpoint runs a p90
  of 8 to 13 s and reaches 42 s, and it is the reading to drop.

  Where a deployment has any backend row, arrival (LB2) decides and radarca
  never paints. Composite input (LB3) decides for the radars arrival cannot
  see, which is KBBX, KDAX and KMUX on the AQPI deployment: a NEXRAD reaches the
  composite by a path with no arrival check, so composite input is the only
  thing Sentinel observes about them. A radar with no backend row anywhere
  reads unknown rather than borrowing radarca's opinion.

  The test deployment has no mount and keeps painting from radarca, and
  the tier is decided by rows rather than by a stage key, so a
  present-but-empty LB2 falls back instead of graying the fleet.

  The collapsed radar rows on the dashboard take the same verdict, so a pin
  and a row header cannot disagree about one radar. Expanding the row still
  shows every reading. 58 assertions in
  `validation_tests/js/test_radar_status.mjs`.

### Added

- **Tilt imagery reads the mount instead of radar-display.**
  `radardisplay.engr.colostate.edu` serves
  ``backend_root`/htdocs/` verbatim: the URL path
  `/<RADAR>/images/el_<n>/<moment>_<frame>.png` is the path on disk. Two
  frames fetched over HTTP on 2026-11-21 matched the files byte for byte.
  All five X-band radars and FLOW are live there on the 2-minute cadence,
  with `json/el_<n>/radar_plot_<n>.json` beside them.

  `tilt_steps` and `tilt_image` read the tree where one resolves and fall
  back to HTTP where none does. The archive key is unchanged either way, so
  the LRU, the single-flight, the negative cache and every captured frame
  carry over. One `tilt_steps` call stops being seven JSON fetches against
  an origin whose certificate has already lapsed once.

  `SENTINEL_TILT_ROOT` and `SENTINEL_TILT_HOST_PATH` are new, for a
  deployment whose tilts are not under `SENTINEL_BACKEND_ROOT`. AQPI leaves
  both unset: the tree is `htdocs/` inside the main archive mount, so the path
  derives. XQPI needs them, because FLOW's frames sit under the AQPI root on
  the main archive while an XQPI stack mounts only the secondary archive.

- **The stream-gauge site list ships with Sentinel.** It was fetched from
  `radarca/data/stream_data.csv` on every cold start. The two per-COMID
  series are rows of files on the main archive, under `PRODUCTS/National_Water_Model` and
  `PRODUCTS/StreamGauge_Obs`, and were matched value for value against the
  live API; the site list is on no share reachable from either deployment. A
  grep for its `LatSite` column across `the main archive root` and
  `the QPE staging root` found nothing, and
  `web-files/streamgauge_data/{forecast,observation}` is empty.

  At 16.7 KB with a Last-Modified of 2026-01-09, carrying it costs less than
  reaching for it. `backend/reference/stream_sites.csv`, deliberately not
  under any directory named `data`, since `.gitignore` carries an unanchored
  `data/` that drops a file under one at any depth.
  `scripts/fetch_stream_sites.py` refreshes it and refuses to write a
  shorter list over a longer one without `--force`.

- **The daily report takes a custom title.** The subject line and the email
  heading both read "AQPI Sentinel" on every deployment, so an XQPI instance
  sent reports signed as AQPI. Settable from the digest admin page, capped at
  48 characters, falling back to the deployment's own name.

- **The color ramps are measured from the producers' own colorbars.** A
  legend and a cursor readout both rest on knowing which value each painted
  color stands for, and the plan assumed those tables would be transcribed
  from radarca's site. The authoritative ones were already on the mount, one
  `<prefix>_colorbar.png` per moment, and they are read rather than copied.
  The map draws the legend as themed SVG rather than as a proxied PNG, which
  reads in both themes, scales at phone width and can carry a converted
  unit. It appears for a radar and moment whose ramp was measured, and stays
  away where no measurement exists.

- **Hovering a radar overlay reports the value under the pointer.** A
  discrete ramp gives the band and a gradient gives a single value. It
  reports nothing over empty sky, over the map background and over any color
  no stop sits within tolerance of, which is what the ramp measurement was
  for: a guess there would put a number on a pixel that means nothing.

- **Six products offer their second unit.** Those products publish it as its
  own subtree, `details_<unit>.json` beside the canonical manifest and
  `images/<unit>/` beside the canonical frames, and the map can ask for
  either. A unit's manifest lists its own frames at its own times.
  Therefore the step list is fetched per unit, and a unit whose frames have
  stopped is marked stale rather than shown as current.

- **The address bar carries the view.** A link holds the product, the
  frame's time, the active radars, the moment, the unit, the overlay toggles
  and the camera, and reading one back reproduces what the sender saw. A
  link opened in a browser that has never seen this console comes up on the
  same frame of the same product with the same radars and overlays.

- **Two panes can be compared, locked in time and view.** Each pane owns its
  product, radars, moment, unit and overlays, while the camera and the frame
  time are shared, which leaves the thing being compared as the only
  difference on screen. A pane whose product publishes no frame at the shared time lands
  on the nearest frame it has and says how far that is, "8m behind" beside
  the product name, because two panes an hour apart are as convincing as two
  a minute apart. The frame barrier spans both panes: each hands the page
  the swaps its own barrier produced and neither paints a new minute while
  the other is loading. The wait is 400 ms, measured from the stagger
  between step-driven arrivals rather than chosen.

- **The console takes the keyboard.** Arrows step time, shifted arrows pan,
  space plays. The bindings are owned per control kind, which leaves a
  focused slider its arrows and a focused button its space. The time
  strip places each frame at its own time and draws the gaps as gaps, since
  an evenly spaced strip said the record was continuous when it was not.
  Playback runs at 0.5x, 1x, 2x or 4x, and the composite, the radars and
  NEXRAD each take their own opacity.

- **A measure tool, a PNG export, and a place search.** Distances are
  great-circle, because a planar measurement on Web Mercator coordinates is
  long by the secant of the latitude, 27% at 38 degrees north, and bearings
  are true with every label saying so. The export burns the caption and the
  color bar into the pixels, so a frame pasted into a thread carries its
  time and its scale. The search runs on this deployment's own datasets, the
  radars, the reservoir file and the HUC-8 watersheds, with no outside
  geocoder, because the CSU namespace has no public internet route and a
  search that works on a laptop and fails on the operators' machine is worse
  than none. Below 560 px the layer panel starts closed, below 720 px the
  time axis takes its own row, and below 900 px the comparison panes stack.

- **A composite shortfall is reported on the composite's own row.** With
  arrival deciding the pin, a radar arriving on time and missing from the
  latest composite run reads healthy, and that fault belongs to the
  composite rather than to the radar. The Products rail now carries a radar
  input count under the composite, with each short radar and its own status
  named, so a radar absent from the run and one whose contribution went
  stale stay distinguishable. Each rail answers one question.

  Which product that row belongs to is a profile's own answer, since
  nothing links a composite run log to a product id. `COMPOSITE_PRODUCT`
  declares it, `comp_ref` on AQPI and `composite_ref` on XQPI, import
  refuses a value absent from that profile's `PRODUCTS`, and
  `/api/version` carries it to the rail. A backend that predates the field
  names no product and the rail shows no input row, because attaching a
  composite's fault to a guessed product is worse than leaving the reading
  in the radar rail alone.

- **The radar hover card lists every stage that reported the radar**, each
  labeled by what it observes (arrival, composite, radarca) and carrying
  its own status, with the pin's row brightened. A divergence between the
  disk and radarca stays findable without a new map symbol.

- **A visual baseline for the map console**, in `validation_tests/visual`.
  `?diag=probe` publishes a snapshot of the map's structure (the camera,
  every layer in paint order, the sources MapView adds, and the paint and
  layout of each layer on them), `capture.py` drives 28 prefs states through
  it, and `compare.py` diffs two captures. Slice 3 moves 3,277 lines of
  MapView into modules and has to show that nothing user-visible changed,
  and the map had no test of any kind until now.

  Structure rather than pixels. The imagery under the overlays is live, so a
  pixel diff an hour apart is mostly noise, and a screenshot cannot see a
  layer inserted at the wrong `beforeId`.

  Running it twice against unchanged code is what made it trustworthy, and
  it found five ways to disagree with itself: a fixed wait that caught the
  forecast composite only on some runs, a fresh `blob:` id each load,
  `Date.now()` baked into the burn-scar paint expressions, the tilt
  overlay's corners following the scan's own `center` and `range_km`, and
  `watershed-line` landing on either side of `burn-scar-line`. The first
  four are handled. The fifth is a real race in the current code, so a state
  whose own two loads disagree is recorded as unstable and an order change
  on it is reported as a warning.

### Fixed

- **The moment vocabulary comes from the profile.** Three of the five
  moment buttons on the XQPI deployment answered 400, because the console
  carried AQPI's five labels as a TypeScript constant and XQPI spells two
  of them without the space. A deployment's own profile now supplies them.

- **Backend freshness counts only published frames.** The LB1 scan took the
  newest modification time in the directory, including the `.tmp` file a
  publisher writes while a frame is landing, so freshness could be measured
  from a burst rather than from the newest readable frame. The denylist of
  suffixes becomes a positive filter on image extensions, and the count of
  what it skipped is reported as a metric.

- **Playback keeps moving when every frame is blank.** It parked on one
  frame whenever every frame in the list was quiet and the list was no
  shorter than the skip bound plus one. The control still read as playing
  while the time axis stood still. Seven tilt frames on a clear day are
  exactly that shape, since the bound is six.

- **A link's camera survives being opened.** `applyLink` runs during mount,
  ahead of the map's constructor, because the product and radar ids it sets
  have to be corrected against what the deployment publishes first, and the
  camera branch quietly did nothing when there was no map to jump. A link
  opened in a fresh browser restored the product, the radars and the
  overlays and then showed them at the default view.

- **A follower pane loads the frames it moves to.** In compare mode
  `followTime` moved the pane's step index and nothing else, so its
  scrubber tracked the primary while its imagery stayed on whatever it had
  last fetched. The panes read as locked and were showing different
  minutes.

- **The layers panel counts every layer that is on.** It counted the
  composite, NEXRAD and the active radars, and the six geography toggles sat
  under it uncounted, so with every overlay on the header read "2 on" above
  a list showing eight. The expression was also duplicated in the open panel
  and its collapsed badge. Found while reading a baseline screenshot.

- **`x-sentinel-cache` stops crediting the mount for network reads.** The
  header read `mount` whenever a fetcher was passed. The tilt routes have
  passed one for radar-display over HTTP since they were written, so every
  tilt frame crossing the network was labeled a local read, in the one
  header whose job is to say whether a deployment is still reaching out.
  `origin_url` separates them: a caller reading a file names no origin.

- **Three places printed a separator belonging to a value that could be
  empty.** The navbar read "AQPI SENTINEL ·" with nothing after it, the
  mobile more-page trailed a dash, and an export taken before `/api/version`
  answered carried "AQPI Sentinel ·  · XSCV" into a thread.

- **HTTP 500 on Velocity, Zdr and PhiDP for every radar.** `latest_xband_scan`
  handed `_serve_source` a filesystem fetcher whether or not a tree was
  mounted. Reflectivity hid it by being the one archived moment.

- **A malformed step manifest no longer scrubs backwards.** `fcst_temp`
  published 131 steps holding 75 distinct times, one run out to the 27th and
  then a jump back 4.4 days over the same ground. The console orders and
  deduplicates, keeping the later entry for a repeated time and reporting
  what it dropped. A step whose time cannot be read stops the sort rather
  than being lost from it.

### Removed

- **`StatusLocatorMap.svelte`.** Nothing referenced it once the dashboard's
  map came out. Recoverable from git if the locator is wanted on a page of
  its own.

- **The two explanatory notes under the sheet-altitude slider.** They
  printed caveats where a console should show state. Both facts still hold
  the code to its shape, so they live in the comment above the slider, and
  the slider keeps its title for a reader who wants them.

## [0.14.1] - 2026-11-20

Image QC went quiet on both CSU deployments instead of growing.

### Fixed

- **`layer4_image` is imported on every profile.** [0.14.0] silently dropped
  all 9 image-QC checks on the AQPI deployment and registered none of the 5 new ones on
  the XQPI deployment. Both went from 84 and 15 checks to 75 and 10, with no error
  anywhere.

  `checks/__init__.py` imports `_ALWAYS` plus `RADARCA_ONLY_MODULES`. Taking
  `layer4_image` out of the second list, so it could run without a display
  tier, put it in neither, and its own docstring says what happens then: a
  module in neither is never imported. The import list has room for one
  answer and this module now has two possible sources.

  It joins `_ALWAYS` and gates its own registration on having a source, the
  pattern `layer0_network` already uses for its RadarCA-only probe. A
  deployment with neither a mount nor an origin gets no image QC, which is
  honest rather than a check failing forever.

  `validation_tests/test_profiles.py` exists to catch this and was not run.
  It also carried the old truth that xqpi registers no L4, which was right
  until [0.14.0] and is updated rather than worked around.

## [0.14.0] - 2026-11-20

Something finally opens a product frame on the deployment where nothing did.

### Added

- **Layer 4 image QC runs against the mount.** LB1 answers whether a file
  arrived and never opens it, so a producer writing truncated or empty PNGs
  stayed green. The XQPI deployment showed that live: requests for the newest composite
  frame returned 502 from the PNG signature check while LB1 called the
  product healthy, because no check on that deployment read a frame's bytes
  at all. It registered no L4 stage, since `layer4_image` sat in
  `RADARCA_ONLY_MODULES` and fetched everything over HTTP.

  L4 now prefers the mount, the same rule the serving path uses, so it
  inspects the bytes an operator will be shown. A failed mount read is
  reported rather than quietly retried against RadarCA, because noticing
  when the tree is wrong is the reason to run. Without a mount the HTTP path
  stands, and the test deployment still uses it.

  Targets moved from the module into the profile, because the ids differ.
  AQPI keeps its six radars and three mosaic products. XQPI gains FLOW plus
  all four published products, since one producer writes them all and a
  truncated write is not product-specific. That is 5 new checks there, with
  the 9 on AQPI unchanged.

### Changed

- **`x-sentinel-cache` names the origin rather than the tier.** It reported
  `upstream` for a local read, which became misleading in devtools at the
  moment that header started answering the interesting question. A frame
  read off the published tree now says `mount`.

## [0.13.1] - 2026-11-20

The scrubber came back with two days on it.

### Fixed

- **A moment listing is bounded to a recent window.** [0.13.0] handed the map
  everything on disk. The published tree keeps whole days where RadarCA
  served a rolling hour, so `radar_steps` went from 18 steps to 872 on
  the AQPI deployment and 1032 on the XQPI deployment, spanning 44 hours instead of 51 minutes.

  The timeline stretched across two days, playback at the 900 ms dwell took
  13 minutes rather than 16 seconds, and the frontend prefetches a NEXRAD
  frame per step, so the step count multiplied work in the browser.

  The default is now the last hour. That is what RadarCA served, and what
  the map was built around. The two-day directory scan stays, because it is about
  reaching yesterday's files just after 00:00 UTC rather than about how many
  frames to return.

## [0.13.0] - 2026-11-20

Sentinel stops asking RadarCA for imagery it can read off the mount, and
FLOW's radar overlay works for the first time.

### Changed

- **Radar frames and products are served from the published tree.** The map
  fetched every frame from RadarCA, for bytes rendered onto a mount Sentinel
  already reads for every other check. That put an origin whose p90 on a
  status endpoint ran 8-13 s, with half-hourly episodes reaching 42 s, in
  front of every scrub.

  The choice is keyed on whether the tree is mounted, never on the profile.
  The test deployment runs the aqpi profile with no
  `SENTINEL_BACKEND_ROOT`, so it has no tree to read and keeps RadarCA as
  its only origin. Keying on the profile would have passed on both CSU
  deployments and left the test deployment with an empty radar overlay.

  With a mount the chain is the tree, then Sentinel's own archive, and
  RadarCA is never asked. The archive tier still earns its place because a
  wedged NFS mount answers neither `listdir` nor `open`, and it held 95-100%
  of each radar's rolling window when measured on 2026-08-28, so the map
  degrades to slightly behind rather than to dark.

  Logical source strings keep their `xband_chivo/<folder>/<name>` shape, so
  the LRU, the archive, the single-flight and the negative cache stay keyed
  as they were and nothing stored before this is orphaned.

  The prewarm sweep follows the same path. It was pulling 445 frames every
  300 s through RadarCA, and now fills the archive from the tree instead.

### Added

- **FLOW's radar overlay.** `radar_steps` on the XQPI deployment returned zero steps
  for every moment and `xband_scan.png` answered 404, because FLOW's frames
  have never been reachable over HTTP. They sit on the secondary archive at
  `PRODUCT_IMAGES/%Y/%m/%d/FLOW/<moment>/`, 472 frames per moment per day at
  a 150 s cadence, and are read directly now.

  XQPI also gains the moment vocabulary it was missing. Its directories and
  filenames use the moment name unchanged where AQPI renames four of its
  five, so `radar_steps` resolved Reflectivity to AQPI's `CorrReflectivity`
  and found nothing.

### Fixed

- **The NEXRAD and AQPI moment prefixes are confirmed against the tree.**
  Reading the mounts settled two things that had only ever been inferred
  from RadarCA's API. The prefixes on disk match `MOMENT_TO_PREFIX_DEFAULT`
  and its CBAND special case exactly, so the X-band RhoHV gap in
  `EXPECTED_ABSENT_MOMENTS` is a property of the tree. XQPI publishes only
  elevation 3.5, matching `ELEVATION_PUBLISHED`.

## [0.12.2] - 2026-11-20

The dashboard's sparklines stopped updating on the one deployment large
enough to trip a cap, and did it in the shape that means "this upstream has
stopped".

### Fixed

- **The sparkline refresh is batched under the endpoint's own cap.** It sent
  every series in one request. `metrics_recent` raises 400 above
  `_MAX_SERIES`, which is 64, and the AQPI deployment registers 84 checks, so every
  poll tick failed outright, and no metric sample reached the browser after
  the initial seed.

  The symptom is the one that endpoint exists to prevent. Sparklines render
  at page load and then never receive another point, while the component's
  5 s ticker keeps advancing its window, so the trace drains away from the
  right edge on a perfectly healthy system. An emptying right edge is what
  that component uses to report a dead upstream, the signal it was
  rewritten to carry after the 2026-05-19 outage.

  Only production was ever large enough to cross the cap. The test deployment registers
  45 checks and the XQPI deployment registers 10, so this survived four releases
  unseen. Raising the cap was the alternative and was dropped, because it
  moves the cliff rather than removing it.

  Measured on the AQPI deployment before the fix, with the boundary confirmed by hand
  at 64 series returning 200 and 65 returning 400. Verified after against
  that deployment's real backend: zero requests of status 400 or above,
  against three per twenty seconds before. 28 assertions in
  `test_metrics_batching.mjs` cover the sizes around the cap, the rejected
  batch sizes and the merge.

## [0.12.1] - 2026-11-20

Two map layers were carrying AQPI's geography onto a deployment that is
375 km away from it. On the XQPI deployment one of them produced no overlay at all and
the other produced a toggle that appeared to do nothing.

Both were found by reading that deployment directly rather than by reasoning
about the code, and the second corrects a claim made while planning this
work. The pixel dimensions of a NEXRAD request set the resolution it renders
at. Where it lands comes from its corner coordinates.

### Fixed

- **The composite picker selects a product the deployment actually
  publishes.** On the XQPI deployment the map opened with no overlay, a blank picker
  and a scrubber reading "pick a composite to scrub", while
  `product_steps?product_id=comp_ref` returned 404 four times in the first
  twenty seconds. `comp_ref` is AQPI's id; XQPI publishes `composite_ref`.

  The vocabulary was never consulted on three load paths, the fallback was
  never validated against it, the vocabulary itself described AQPI, and the
  correction ran too early to survive. `loadPrefs()` returned `DEFAULT_PREFS`
  straight from three early exits, on a first visit, on corrupt JSON and
  when storage throws, without consulting the vocabulary it was handed, and
  the first-visit path is the common one rather than an edge case.
  `pick()` returned its fallback unchecked, so even a correct vocabulary
  could not reject the value. `prefsVocabulary()` built its composite list
  from the map's own `COMP_EXTENT` table, which describes AQPI everywhere.
  And the correction in `onMount` ran before `applyPrefs`, which assigns the
  composite straight from the restored blob and handed the value back. The
  loader also fired once with the module default before the site payload
  arrived, which cost a 404 on every XQPI page load.

  Verified by running the frontend against both CSU deployments' real
  backends through a local proxy, with nothing deployed. The XQPI deployment selects
  `composite_ref` with a populated 31-step scrubber and no 404s, and
  the AQPI deployment is unchanged with reflectivity painted and 31/31 steps.

- **The NEXRAD mosaic is requested over the deployment's own box.** All three
  places that need a box took `EXTENT_LARGE`, which is Northern California,
  so XQPI fetched a mosaic over Sacramento and placed it 250 km off screen.
  The two boxes do not even touch, since `EXTENT_LARGE` bottoms out at 36.5N
  against XQPI's northern edge at 35.027N.

  The box now comes from the profile's own composite extents rather than from
  a second piece of configuration. On AQPI that changes nothing twice over,
  because `/api/version` sends `comp_extent` as null there and the constant
  it falls back to already holds the `comp_ref` box. Measured against the
  live service at three 5-minute marks: XQPI's box returns 14,252 to 16,946
  bytes painting 1.00% to 1.34% of its pixels, against the 0.05% a no-data
  response paints, and AQPI's paints 5.14% to 10.92%, in line with the 7.7%
  to 13.8% characterized in [0.11.0].

  `WIDTH` and `HEIGHT` are deliberately untouched. MapLibre places the PNG by
  its four corner coordinates, so they set the resolution the mosaic renders
  at and never where it lands.

## [0.12.0] - 2026-11-17

Playback stops reassembling itself in front of you, and the map stops
arguing with the dashboard about which products are stale.

Both came from measuring rather than reading. The playback fault was the
opposite of what the code suggested, and the staleness fault had been
hidden by the timezone bug [0.10.0] fixed.

### Changed

- **Every layer of a playback frame now swaps at once.** Each overlay used
  to apply the moment its own image decoded, so a step arrived on screen in
  stages and the map showed a composite from step N beside a radar from
  step N-1. Sampling the canvas at ~11 Hz through 70 s of playback, 65% of
  frames at six radars landed in two or more visible stages up to 232 ms
  apart, against 30% at one radar. After the change: 12% and 3%.

  The cadence was never the problem. Frames landed within 3-4% of the
  intended interval at every radar count and none ran late or was dropped,
  which is what ruled out the timer outpacing the loads.

- **Playback no longer slows down as products are added.** The radar loads
  awaited each other in turn, leaving the four-slot decode budget holding
  one image at a time, and the interval added 180 ms per radar on an
  assumption the measurement contradicts. Loads now run together and the
  loop waits for the frame rather than guessing at it, so a slow frame
  delays the next instead of being painted over by it. Six radars went from
  1.80 s a frame to 0.888 s, and one, three and six radars now all run at
  about 0.89 s where they used to run at 0.96 s, 1.33 s and 1.80 s.

### Fixed

- **The "not current" banner follows L1 instead of its own threshold.** It
  applied a flat three hours to every product while the backend holds a
  per-product `max_freshness_s` running from 360 s for the composites to
  90,000 s for `max_water_*`. Across a 250-to-1 range a single number is
  wrong both ways: `max_water_depth` raised the banner at 3.2 h against a
  25 h expectation, with L1 reporting pass on the same product in the panel
  beside it, while a composite whose feed had died stayed unmarked for
  three hours against a six-minute expectation. The second is the failure
  the banner exists to catch.

  The verdict now comes from the same L1 rows the product picker already
  marks, so the two surfaces cannot disagree and no threshold is duplicated
  in the frontend. Copying `max_freshness_s` across was the first plan and
  was dropped on measurement: across 24 samples of healthy operation
  comp_ref ages ran a median of 293 s and a maximum of 366 s, so its 360 s
  expectation sits inside the normal spread and 8% of healthy samples would
  have raised the banner. L1 owns that threshold along with the tolerance
  it applies before calling a product failed.

## [0.11.0] - 2026-11-16

Two map layers were showing less than they had. One was blank in the state
an operator sees first, and the other was drawing a hole where the data it
needed was available all along.

Both were found by comparing against the source rather than by reading the
code, and the second corrects a claim [0.10.0] made confidently and wrongly.

### Fixed

- **The NEXRAD overlay is no longer blank in the live view.** It requested
  Iowa State's time-enabled WMS and sent no `TIME` whenever the scrubber sat
  at the live end, which is where it sits by default. That endpoint does not
  fall back to the newest slice; it answers 200 with a near-empty image.
  Measured at the same bbox and size, no `TIME` returned 5,057 bytes and
  painted 0.05% of its pixels, while every 5-minute mark from the current one
  back to 40 minutes returned 67-111 KB and painted 7.7% to 13.8%. The layer
  appeared only if you scrubbed back a step.

  This is the worst failure the layer can have, because it is the
  independent check on AQPI's own products. An operator reading it would
  have taken "nothing drawn" for "the other network sees nothing here". The
  live frame now carries an explicit time snapped to the current 5-minute
  mark, which also holds the URL steady long enough for the frame caches to
  work. No lag is subtracted, because the current mark already serves.

- **Stream-gauge popups show observed flow up to the current hour.** The
  observed series was requested with a bare date, which returns the day
  ending at that date's 00Z, so late in the UTC day the trace stopped up to
  24 hours short of the forecast.

  [0.10.0] described that hole as the upstream's own shape and drew it as a
  labelled band. That was wrong. Both stream endpoints accept `YYYYMMDD_HH`
  and return the 25 hours ending at the hour given, so observed now runs to
  the current hour and overlaps the forecast as it does on the upstream's
  own chart. The earlier conclusion came from testing one argument form and
  generalizing from it, without first comparing against how the source
  renders the same site.

  The gap band is kept, since a hole remains possible, but it now reports
  that observations for that site are behind rather than explaining a shape
  the chart always had.

### Changed

- **"ground truth" is gone from the NEXRAD toggle.** The two networks do not
  measure the same thing at the same height, S-band at long range on a
  higher beam against X-band close to the ground, so disagreement at the
  edges is expected rather than diagnostic. The layer tells an operator a
  storm is real and does not adjudicate intensity.

- **The tilt elevation picker names the display tier instead of addressing
  it**, reading "Default (RadarCA)" rather than the 28-character hostname
  carried in the header.

## [0.10.0] - 2026-11-16

Three ways the map could show you something older than it looked, and a
chart where there had been a list of numbers.

None of the three announced itself. A stale banner over live data, a frame
time frozen at page load, and a camera setting overwritten with the value
that replaced it all read as working software, which is why each was found
by measuring the deployed instance rather than by reading the code.

### Added

- **Stream-gauge popups draw a hydrograph instead of listing numbers.**
  Clicking a real-time site printed its series as key:value pairs, 25 of
  them for the observed window and 18 for the forecast. Both series are the
  same measure, so they share one axis, and it starts at zero because flow
  has a true zero: autoscaling would draw a dry creek's daily wobble with
  the same swing as a storm. Forecast is dashed as well as differently
  colored, so the two never depend on hue, and both palettes were validated
  against their own surface in each theme.

  The gap between the two series is the upstream's shape, not a dropout.
  `get_observed_stream_data` serves whole days ending at 00Z and refuses
  any date past today, so the newest observation available is the last UTC
  midnight while the forecast starts about an hour before now. That leaves
  up to 24 hours uncovered, widest just before midnight. The chart bands
  and labels the gap rather than bridging it with an older forecast run,
  which would put predictions where a reader looks for observations.

  No unit is printed, because the upstream publishes bare numbers and
  documents no unit for them.

### Fixed

- **The "not current" banner no longer appears over live data.**
  `/api/upstream/product_steps` publishes UTC without a `Z` or an offset,
  and ECMAScript reads an unmarked date-time as the viewer's local time, so
  every composite age was wrong by that viewer's offset. West of UTC a
  stale product could read as fresh; more than three hours east of it every
  live product read as stale. Measured against a six-minute-old composite
  in five zones: no banner at Denver, UTC or Berlin, banner at Kolkata and
  Auckland. The suite that guards this now runs once per zone, because
  reading an unmarked timestamp as local time is correct at UTC and a test
  run only there passes against the bug.

- **The banner no longer reports the previous product's age under the new
  product's name.** `composite` changes the instant the picker is used
  while the step list catches up later, and the age was computed from
  whichever list happened to be in hand. The list now records which product
  it describes. A slow upstream widened the window to seconds, which is why
  this was visible on the AQPI deployment and nearly invisible elsewhere.

- **An open page's timeline keeps up with the live edge.** The step list
  was built once per selection and never refreshed, so the newest frame the
  scrubber could reach was the newest frame that existed when the page
  loaded. Measured: the scrubber read 22:14 for a 7.6 minute watch while
  the API advanced to 22:22, and only a reload moved it. It now reloads on
  the existing 120 s tick, holding the operator's position by timestamp
  rather than by index.

- **A radar's frame listing can no longer freeze until a restart.** The
  background refresh read radarca alone, and the local archive was
  consulted only on a completely cold cache, so where the upstream listing
  fails every time the listing froze at the first request after start while
  L4 went on archiving a frame every 120 s. It now falls back to the
  archive. The refresh task also held no strong reference, and because its
  dedup key is cleared in that task's `finally`, a collected task would
  have frozen that radar permanently.

- **A camera pitch set by hand survives a reload.** The 3D-terrain refresh
  eased the camera flat whenever the toggle was off, and it runs at load
  and on every theme swap rather than only on a click. The `moveend`
  handler then persisted the flattened value, so the setting was destroyed
  rather than ignored. A seeded pitch of 42 read back 0; it now reads 42.

## [0.9.0] - 2026-11-16

The map gains a layer about the ground rather than the weather. Rain falling
on a recent burn scar is a different event from the same rain falling
anywhere else, and the map showed only half of that conjunction.

It also carries the fix for a load-order bug the new layer ran into and could
not work around, which had been quietly dropping saved overlay toggles since
those layers shipped.

### Added

- **Burn-scar overlay on the map, for both AQPI and XQPI.** CAL FIRE
  perimeters, shaded by how long ago each burned, with an age slider beside
  the toggle. The slider runs 1 to 5 years and opens at 2, which is where
  post-fire debris-flow risk is highest. Intense rain over a recent scar is
  the case the layer exists for, so the fill stays faint and the outline
  carries the shape: at full opacity a stack of nested perimeters hides the
  QPE composite underneath, which is the thing being watched.

  This is the first overlay whose data is clipped per deployment rather than
  shared. `burn-scars-aqpi.json` covers the Bay Area composite extent,
  `burn-scars-xqpi.json` the Southern California one, and `/api/version`'s
  `profile` now reaches the frontend so the map can pick the right file. The
  XQPI case is the pointed one: the Eaton perimeter's western edge sits
  within a few hundred meters of FLOW.

  Regenerate with `scripts/fetch_burn_scars.py` after CAL FIRE publishes a
  season, which happens the following spring. The panel shows the newest
  ignition date in the file, so an empty recent window reads as the
  publication lag rather than as no fires. See `docs/MAINTENANCE.md`.

### Fixed

- **A persisted map layer no longer stays dark until you toggle it by hand.**
  On initial load `styleReady` was set *after* `addBaseSourcesAndLayers`, and
  every `refresh*` that call runs early-returns on `!styleReady`. So a
  watersheds, reservoir, terrain or stream-gauge toggle restored from saved
  settings rendered nothing on arrival: the panel read ON and the map was
  bare, and the layer appeared only once something poked it. The theme-swap
  path has ordered this correctly, with a comment saying why, since it
  shipped; the load path did not. Found while adding the burn-scar layer,
  which could not work around it.

## [0.8.6] — 2026-11-01

One fix, in the surface most likely to be trusted at a glance: the map drew a
radar green when nothing had reported on it. On XQPI that was every radar, so
the FLOW marker was green regardless of what the radar was doing. No
configuration change and no migration; the map simply stops claiming health it
cannot observe.

### Fixed

- **The map drew a radar green when nothing had reported it.** `MapView`
  derived each marker's status from the `L2` stage alone and defaulted an
  unmatched radar to `pass`. On XQPI that is every radar: `layer2_radar` is in
  `config.RADARCA_ONLY_MODULES` because nothing serves FLOW over HTTP, so the
  stage registers no checks, and FLOW rendered green regardless of what the
  radar was doing — through an outage of any length. FLOW's real reading was in
  `LB2` the whole time, which is why the dashboard and the mobile map were
  right while the desktop map was not.

  Two further surfaces carried the same default. The picker's **down** button
  filtered on `(radarStatus[id] ?? 'pass') !== 'pass'`, so on XQPI it selected
  nothing however broken the fleet was; it now composes `isAlerting`, which
  excludes `skip` as well as `pass` — a radar nothing reported is unknown, not
  down. The range rings took the marker's default and so were mis-coloured with
  it.

  The rule now lives once, in `$lib/radarStatus`: worst reading across
  `L2`/`LB2`/`LB3`, fleet-correlation and DROPS-producer rows excluded, and a
  radar with no reading anywhere resolves to `skip`, never `pass`. The mobile
  map had already grown the correct reducer inline and is switched onto the
  shared one, so the two copies cannot drift again. Covered by
  `validation_tests/js/run_radar_status.mjs`, whose load-bearing assertion is
  the one about absence — every other assertion in it passes while the bug is
  live.

## [0.8.5] — 2026-10-12

One fix: the last L1 sub-check a retroactive reprocess could not touch now
can be. No configuration change, no upgrade note.

### Fixed

- **`D_cadence` is reprocessable.** Its only input — the median spacing
  between a manifest's step timestamps — was written to `metrics`, and
  `check_runs` stores the payload only (metrics go to `metric_samples`). The
  reprocess engine documented the gap in two places and handled it correctly,
  leaving `D_cadence` at its recorded value rather than recomputing from an
  assumed spacing.

  It became operational when `cadence_s` was set from `/admin/thresholds`:
  `D_cadence` went to `warn` on `water_depth` and `water_level` because the
  stored value no longer matched those manifests' real hourly step spacing,
  and the one tool built to resolve exactly that could not clear it. Since
  `D_cadence` was the only non-passing sub-check, the reprocess moved nothing.

  `median_dt_s` now goes to the payload as well, assigned in one statement
  with the metric so the two cannot drift, and `_reverdict_l1` recomputes the
  verdict under the current threshold blob — mirroring the live branch
  exactly, `cadence_s: None` → pass included. **A row written before this
  change carries no `median_dt_s` and keeps its recorded verdict**; "we cannot
  re-derive this" is left as recorded rather than guessed.

  Duplicated rather than moved, on the codebase's own precedent: LB3 already
  writes its contribution age to both `payload["age_s"]` and
  `metrics["contrib_age_s"]`, and LB1 does the same with a comment giving this
  reason. The tolerance default is imported from the check module rather than
  restated, since a second copy is how a live path and a reprocess path come
  to disagree about one row.

  **Audited for the same shape elsewhere: one hole, not a class.** Every
  metrics key in every check module was checked against what reaches the
  payload. `headroom` is display; `age_s` and `step_count_delta` are
  re-derived from payload keys; `backend_max_age_s`/`backend_silent_s` are
  thresholds re-read from the store by design; `file_count` → `A_present` is
  not a threshold call; `included` is a mirror of `A_included`, which
  `_reverdict_lb3` preserves deliberately; and LB3's `contrib_age_s` is
  already in the payload under a different spelling. `median_dt_s` was the
  only verdict input that existed solely in metrics.

### Note

- The `cadence_s` edit that surfaced this never did what it was intended to
  do. **No scheduler reads `cadence_s` from the thresholds store** — both the
  L1 and LB1 checks set their interval at construction from `config.py` — so
  that panel knob cannot change a poll rate. Its only live effect is the
  `D_cadence` comparison. v0.8.4's `backend_cadence_s` is what actually
  changed LB1's sampling, confirmed in production at 115–123 s against the
  previous hourly. This makes `cadence_s` the third identifier this week
  carrying two unrelated meanings, after `severity_floor` and `cadence_s` as a
  shared L1/LB1 poll rate. Giving `D_cadence` its own `expected_step_dt_s`,
  defaulting to `cadence_s`, is the obvious next step and is **not** in this
  release.

## [0.8.4] — 2026-10-12

A correctness release with one behaviour change and two decisions written
down. Nothing here is a new feature; v0.8.3's staging work is unchanged.

The behaviour change is LB1's sampling interval, which matters only on a
deployment with the backend mounts — so this is the release that should land
on `the AQPI deployment`, together with the `SENTINEL_RECENTFILES_DIR` change v0.8.3
still requires there. See the v0.8.3 upgrade note below; it applies verbatim.

### Changed

- **LB1 no longer samples each product at its own publish interval.**
  `Layer1BackendProductCheck` took its cadence from
  `PRODUCTS[pid]["cadence_s"]`, the UPSTREAM PUBLISH interval, on the stated
  reasoning that there is "no value in running faster than the product is
  published". Sampling a signal at its own period is aliasing by
  construction, and it held for **11 of the 13 products** — the five hourly
  ones at 3600 s against 3600 s, `fcst_precip_rate` at 900 against 900, and
  five at 120 against 120.

  Three costs, two of them observed rather than inferred: a missed publish
  unnoticed for up to a full publish interval at arbitrary phase; a derived
  "observed cadence" that is a property of the sampler rather than the product
  (water_* intervals read as 31–170 minutes, 32% over limit, entirely the
  instrument — two consecutive hourly publishes landing in one sampling gap);
  and a panel threshold edit taking up to an hour to apply, seen directly when
  `max_water_*` picked up an edit in 2 minutes while `water_*` had last run 40
  minutes earlier.

  LB1 now reads its own `backend_cadence_s`, defaulting to
  `config.BACKEND_PRODUCT_CADENCE_S = 120`. Not a fitted number and nothing is
  judged against it: it is the rate `max_water_depth`/`max_water_level` have
  already run at in production, it is the fastest publish any product has, and
  it leaves ≥7x oversampling on the slowest.

  **The requested fix was `cadence_s` 3600 → 300 and would have been wrong.**
  That key is shared with the radarca-facing L1 check, which takes it through
  `derive_check_cadence()` at half the publish rate — so the edit would have
  moved L1 for those products from 1800 s to 150 s, a 12x increase in polling
  against CSU's public service, as a side effect of a change whose entire
  purpose is a local filesystem stat. The two keys are now separate and a test
  asserts L1's rate is unchanged.

- **Route `severity_floor` is renamed `severity_at_least`.** The old spelling
  still loads and logs a deprecation warning naming the replacement; both set
  means the new one wins and the mismatch is logged. This back-compat is
  load-bearing rather than courteous: `Route` ignores unknown keys, so a bare
  rename would have left every existing `alerts.yaml` parsing cleanly with
  **L0's setting silently dropped**, and each deployment carries its own copy.

### Fixed

- **`alarms/router.py` documented a suppression mechanism that does not
  exist.** Its docstring promised three tiers — `floor=warn → notify only on
  broken` — four lines above the sentence that contradicted it
  (`severity_floor` *raises* severity). `_max_sev` returns the higher of the
  two, always, and **nothing on the notification path filters on severity**:
  `evaluate` opens an alarm for any status but pass/skip/inconclusive, the
  step loop fires every due step, `_dispatch` has no severity test.

  Those documented semantics are real but belong to a **different**
  `severity_floor` — the one in `push.py`, on per-device push routing, which
  genuinely filters. One identifier, two opposite behaviours in one system.

  Renaming was chosen over implementing the documentation, because the L0
  route depends on the actual behaviour: it carries the key to be critical
  *at open* in order to page fast (`hold_down: 2m`, "five minutes is too much
  latency to accept"). Under the filtering reading, `critical` would mean
  "notify only once open past 30 minutes", so shipping the documented
  behaviour would have silently delayed the one route whose entire purpose is
  speed. Nothing depended on the filtering reading, because it never existed.

### Decisions recorded (no code)

- **A warn arm for `B_freshness` was considered and declined**, recorded at
  `DEFAULT_BACKEND_MAX_AGE_S` where it would be proposed again. The intent it
  would serve — "a missed publish on a flood product should be visible" — is
  already served by the existing fail at ~1.5x the publish interval; and
  nothing can make a warn quiet, so the arm would open an alarm and re-notify
  hourly on LB1 for every ordinary late publish. That is the v0.8.1 band's
  failure exactly. **The prerequisite for a "late" state is a way to record a
  verdict without notifying, not a threshold.**

- `DEFAULT_BACKEND_MAX_AGE_S` now documents the convention a deployment picks
  between (~1.5x publish interval = one miss fails; ~2.25x = only two or more
  fail) and states that per-product values live in the `settings.thresholds`
  blob, not in that constant. It deliberately records **no** deployment's
  chosen number: the blob has no rationale field, and a comment asserting a
  value it does not control would be wrong the first time someone edits the
  panel.

### Documentation

- The **FAQ is corrected on both surfaces** (`docs/04-faq.md` and the in-app
  `/faq`). Six claims were wrong rather than merely stale, including Q1's "no
  privileged access … reads exactly what a browser would read", false since
  the LB tier and contradicting Q4; two radars that do not exist ("Santa
  Clara", "Sierra" → Coyote Valley, Sawyer Ridge); a cross-reference to the
  wrong question; and the 79-hour outage described as covering five radars
  when the episode covered four sites. A new Q15 covers the daily report,
  which had no entry on either surface. Live counters are dated rather than
  refreshed.

- Both FAQ copies now **point at each other**, because `test_faq_parity`
  compares only the questions and a factual correction applied to one copy is
  silent in the other. An answer-level parity test was considered and
  rejected on evidence — it would not have caught this, since both surfaces
  carried the same wrong claim before and the same corrected one after.

- **Stale check counts** in `docs/02-deployment.md`, `docs/MAINTENANCE.md` and
  `README.md` ("43 checks", "72 checks") now give both configurations,
  measured: **45** display-tier-only, **84** with the backend mounts
  (LB1 13, LB2 7, LB3 19), confirmed against both live deployments. The
  sizing guidance also states that the backend tier adds no upstream requests
  at all, and that what it does add is mount metadata traffic.

### Fixed

- **Retracted: the XSCW finding was never a conjunction.** Three releases of
  notes, two code comments, two doc pages and a test docstring said that on
  2026-10-12 XSCW had zero files staged while `layer2.backend.XSCW` read pass
  with "newest volume 0.5 min ago", and inferred from the pair that volumes
  were not being assembled from arriving sweeps — a break located in the
  assembly step. The two readings are four days apart: the staging emptiness
  was measured 2026-10-12, the LB2 pass 2026-10-08, and the second was reused
  without re-measurement. Re-measured 2026-10-12 19:32Z, XSCW is simply
  **down** — radarca declares DOWN with `obs=0`, the newest sweep
  (`aqpi.scwa-20261012-090852`) stopped at 09:08Z, LB2 fails at 623.7 min,
  `layer3.composite` and `layer3.input` fail, `layer4.xband` skips. Every
  stage reported it correctly, upstream agrees, and an empty staging directory
  is the ordinary downstream consequence of a dead radar once retention prunes
  the last volume (directory mtime 10:16Z). There is no hidden break and
  nothing in the assembly step.

  The generalisable part, and the reason this is worth a changelog entry rather
  than a quiet edit: **a stale PASS is more dangerous than a stale FAIL.** A
  stale fail makes you look at the thing; a stale pass makes you look away from
  it and invent a cause elsewhere. Every other error this week was reading the
  wrong object — this one read the right object at the wrong time, and the
  wrong sentence was adopted precisely because it was the more actionable one.

  No check logic changes: `layer3.input.<radar>` was correct throughout and its
  `alarm_only_depends_on` gate on LB2 is exactly what keeps a down radar from
  paging. What changes is the justification. **The case the check is genuinely
  needed for is NEXRAD** — staging directories holding zero files for eighteen
  days with nothing able to say so — and that is now the example everywhere the
  XSCW one stood. Corrected in `backend/config.py`,
  `backend/checks/layer3_backend_processing.py`, `docs/04-faq.md`,
  `docs/07-deployment-profiles.md` and `validation_tests/test_input_staging.py`.

- Unrelated and still open: the **33.2% composite exclusion on 2026-10-11** is
  not explained by any of the above. 10-12 was a plain outage, so 10-11's
  intermittency is a separate and smaller phenomenon that still needs a cause.

## [0.8.3] — 2026-10-12

v0.8.2's staging check reached production and worked: nine rows live, and
XSCW's break reported by a check for the first time rather than by someone
listing a directory. Getting there took two failed deploys, and this release
is mostly about the configuration that caused them.

> **Retracted — see [Unreleased].** XSCW was not a break the staging check was
> needed for; LB2 and `layer2.radar` already had it, loudly and correctly. The
> radar was down. The check is sound and the case it is needed for is NEXRAD.

### ⚠ Breaking — change `.env.prod` and deploy in the SAME step

`SENTINEL_RECENTFILES_ROOT` is renamed to **`SENTINEL_RECENTFILES_DIR`**, and
it now names the `recentfiles` directory **itself**:

```bash
SENTINEL_RECENTFILES_HOST_PATH=the QPE staging root/PRODUCTS/Radar_processed/recentfiles
SENTINEL_RECENTFILES_DIR=/recentfiles
```

A v0.8.2 config is **wrong** here and is not read, so it fails as unset: the
nine `layer3.input.*` checks do not register and the backend logs the rename at
startup. That is deliberate — see the first entry below. The host path also
narrows from the whole project to the `recentfiles` subtree.

### Fixed

- **`SENTINEL_RECENTFILES_ROOT` is renamed to `SENTINEL_RECENTFILES_DIR`, and
  the old name is no longer read.** The rename is the point, not cosmetic: the
  *meaning* of the value inverted, so the same string is correct on v0.8.2 and
  wrong here. Reading the old name would silently reinterpret a working config
  into nine plausible "staging directory does not exist" rows whose real cause
  is the image tag — a value that is right or wrong depending on which version
  is running is a worse trap than the original name, which at least was wrong
  consistently.

  A stale config now fails as **unset**: the nine checks do not register, which
  is the designed safe outcome, and the backend logs the rename and the new
  meaning at startup. Not fatal — the whole stack refusing to boot over one
  optional check group would be worse than the group being absent.

- **`SENTINEL_RECENTFILES_DIR` now names the `recentfiles` directory itself.**
  In v0.8.2 the code appended `PRODUCTS/Radar_processed/recentfiles`, so the
  setting had to point two levels *above* `recentfiles` — a variable called
  `RECENTFILES_ROOT` that must not name `recentfiles`. It was duly set from the
  name rather than from the code that consumed it, and every one of the nine
  rows read
  `/recentfiles/PRODUCTS/Radar_processed/recentfiles/KBBX`.

  **Config break, affecting the one deployment mid-setup.** Point
  `SENTINEL_RECENTFILES_HOST_PATH` at the `recentfiles` directory and set
  `SENTINEL_RECENTFILES_DIR=/recentfiles`. This also lets the bind mount be
  the `recentfiles` subtree alone: with the join in place, the only workable
  mount was the whole project read-only, wider than the check needs.

  `ops/.env.prod.example` carried the same confusion — it described a container
  path and gave a host path as the example — and is corrected.

- **A root set one level too shallow now says so by name.** The check probes
  the one misconfiguration the old name invited and reports
  "`SENTINEL_RECENTFILES_DIR` points one level too shallow: X does not exist
  but Y does", naming the path that would work. Two stats, only on a path that
  already failed. Deliberately a runtime probe rather than a startup assertion:
  a mount can come up after the process does, and refusing to boot on a slow
  NFS mount would trade this for a worse failure.

- **The DROPS producer check could not detect recovery.** Since v0.7.0 it did
  one stat on `DROPS/<radar>`. Listing settled it on 2026-10-12: every radar
  folder holds **zero direct files and one year directory**, so output lands in
  `<radar>/2026/10/05/` and never touches `<radar>` itself. The one-stat basis
  was verified against a *day* directory and applied one level up.

  The number therefore meant "when something was last added to this folder" —
  all five read an identical 182 h and are owned by a different user from their
  contents, so that was a sweep, not output arrival. And had the producer
  resumed, new files would have landed in a new day directory while the folder
  mtime stayed frozen: the check would have reported the same stall forever.

  So its agreement with the real stall was never evidence that it worked. A
  frozen clock and a stopped producer are indistinguishable in exactly the one
  state it was observed in. It now walks to the files, handles the flat layout
  too rather than assuming the dated one, and falls back a day when the newest
  day directory exists but is empty — the LB2 rollover lesson inverted, since a
  directory created before its first file must not read as output arriving.

  Freshness comes from the DECLARED timestamp in the filename, not the mtime —
  the same choice `LB2_FRESHNESS = "filename"` exists to make, and today's
  finding sharpens rather than softens it: something swept these directories'
  mtimes without writing data, so mtime on this tree is demonstrably not a
  record of arrival. The existing per-radar patterns match DROPS names
  unchanged, so this needed no new table and no new import guard.

  It reads the flat layout, then today and yesterday from the clock (via
  `first_resolvable`, without which all five folders report stalled in the
  first minutes of every UTC day — the LB2 nuisance alarm in a different
  tree), then falls back to a bounded walk so a producer dead eight days still
  reports its true age instead of "nothing today or yesterday". The walk is
  capped at today, so a stray future-dated directory cannot blind it.

  The historical series for `layer3.backend.drops` has been measuring folder
  sweeps rather than output arrival for its whole lifetime; do not re-derive
  anything from it.

  Its own test was passing on the bug: the fixture created empty folders and
  asserted that "a fresh DROPS tree passes", which it did because a
  just-created directory looks new. The fixture now writes real files into a
  dated tree with the folder mtimes deliberately frozen a week back, so the
  assertion distinguishes output age from folder age.

## [0.8.2] — 2026-10-12

Four corrections to v0.8.0's staging check, two of them to things it was
reading rather than to what it computed. The common failure is one thing:
a path or a name that resolved to something PLAUSIBLE but wrong — an
abandoned copy of the input tree, a fallback to a week-old directory, and
two unrelated artifacts both called QPE.

### ⚠ Upgrade note — this release needs an operator action

`SENTINEL_RECENTFILES_DIR` and a `/recentfiles` bind mount are now required
for the nine `layer3.input.*` checks to exist at all. **Set both**, or those
checks will silently not register.

That is the intended behaviour: in v0.8.0 the same path was derived from
`SENTINEL_BACKEND_ROOT` and resolved to a copy of the staging tree abandoned in
March 2026, where eight of nine radars reported healthy against 202-day-old
files. An absent check is better than a confident wrong one, so this setting
has no default and no fallback. See the entry below and
`ops/.env.prod.example`.

### Fixed

- **LB2's layout resolver had a fallback to an abandoned tree.** A radar in
  neither `RADAR_DATED_TREE` nor `_special_trees()` fell through to the flat
  `backend_root/PRODUCTS/DROPS/<folder>` layout, which on the AQPI deployment is 7.6 days
  stale. No registered radar used it — all five X-bands are dated and CBAND has
  its own mount — so it was not reading abandoned data, it was **waiting to**.
  A radar added without a dated-tree entry would have been silently redirected
  to week-old files and reported on them confidently: the same failure as the
  `recentfiles` decoy below, one registration away.

  It now raises, naming the radar and the table to add it to, and the
  registration loop resolves each radar once so the failure is at startup
  rather than on the first tick. Same no-default-no-fallback decision as
  `SENTINEL_RECENTFILES_DIR`: a guessed path is worse than a refusal, and a
  guessed path that resolves to something plausible is worse than both.

- **The staging check was reading a tree abandoned in March 2026, and reported
  eight of nine radars healthy against it.** `COMPOSITE_INPUT_TREE` resolved
  relative to `SENTINEL_BACKEND_ROOT`. The staging tree is not under it: the composite owner
  gave the path as `the QPE staging root/PRODUCTS/Radar_processed/
  recentfiles`, while `backend_root` on the AQPI deployment is the main archive tree
  ``backend_root``.

  That path exists and is not empty. It holds a copy of the staging tree with
  the right eight directory names, the right filename conventions and 20 files
  each, last written 202–207 days ago, and no `SSCB` at all. So eight checks
  reported **pass** against dead data — `layer3.input.XEBY` read "20 staged,
  newest 298254.8 min old" and passed — and the one row that failed, CBAND,
  failed only because the dead tree never had an SSCB. The single error was the
  only true result in the check.

  `SENTINEL_RECENTFILES_DIR` is now its own setting with **no default and no
  fallback**, and its own `/recentfiles` bind mount. Unset, the nine
  `layer3.input.*` checks do not register — a stated absence, because a guessed
  path is worse than an absent check. Same reasoning as `SENTINEL_SSCB_ROOT`.

- **A staged age beyond the tree's whole retention window is now an error.**
  Not a fitted band: this tree prunes to about an hour, so 202 days is a
  contradiction rather than a close call, and it says the ROOT is wrong rather
  than blaming the radar. This is what would have caught the decoy on the first
  tick.

  Worth recording honestly: removing the unjustified 900 s band an hour earlier
  was right on its own terms, and it is what hid this. With `B_fresh` enabled
  all eight would have reported ~290,000 minutes stale immediately. The lesson
  is not "keep guessed bands" — it is that switching a judgement off can take
  an unrelated guarantee with it, so look for what else goes dark.

- **An absent staging directory now explains itself.** The summary carries the
  **resolved path** rather than only the payload — two sessions guessed for two
  rounds at the directory name and the bind mount while the answer sat in
  `payload.path`. On absence the check also lists the parent and reports the
  siblings' newest age: a name list alone is the trap the decoy springs, since
  it had all the right names, and only age distinguishes "wrong name" from
  "dead tree".

## [0.8.1] — 2026-10-12

Four corrections to v0.8.0, every one of them found by independent
measurement rather than by re-reading the code. Two were in constants and
wording I had written hours earlier; the author's own review caught none of
them.

### Fixed

- **LB2 said "newest volume" while reading one PPI sweep per file.** On the
  filename basis the dated tree holds a sweep per file, not a volume: measured
  across 4,004 files on XSWR and XSCR, every file carries its own declared
  instant (2,154 instants for 2,154 files; 1,850 for 1,850; zero shared, stable
  hour by hour). What groups them into a volume is the sequence field — four
  elevations to a sequence — which this check does not read.

  Now "newest observation", not "newest sweep". CBAND comes off a different
  tree from a different producer whose names carry no elevation or sequence,
  and FLOW on xqpi is equally unmeasured, so naming them all "sweep" would
  trade an inaccuracy about five radars for one about two. "Observation" is
  what `_newest_declared` actually returns and asserts nothing about the
  object; what the object is, per radar, is still open.

- **Correction to the v0.8.0 notes:** the staging check's entry said LB2 and
  `layer3.input` read "different paths". They read different **objects** — the
  DROPS dated tree holds one PPI sweep per file at one elevation, `recentfiles`
  holds an assembled volume of four. Their freshness numbers are therefore not
  two views of one quantity and must not be reconciled or used to check each
  other; a discrepancy between them is structural. ~~It also narrows the XSCW
  finding: sweeps are arriving and no volume is being assembled or staged from
  them, which points at the assembly step rather than at transport.~~
  **Retracted — see [Unreleased]:** the two readings were four days apart, so
  they locate nothing. The different-objects point itself stands.

- **The staging check shipped with a threshold that would have paged three
  times an hour, indefinitely.** `composite_input_stale_warn_s` went out in
  v0.8.0 at a uniform 900 s, described in its own comment as "a ceiling, not a
  characterisation". Measured the same afternoon over ten ticks: NEXRAD
  newest-declared ages reach 826–855 s against X-band's 323–440 s, so 900 s
  left 45 s of headroom over the worst observation in a five-minute window —
  and `alerts.yaml` routes `stage: LB3` to the standard policy with hourly
  repeats, making that three recurring pages rather than dashboard noise. It
  was also one number across three delivery mechanisms, reproducing in a
  brand-new check the per-class error already recorded against
  `COMPOSITE_CONTRIB_FAIL_S` two sections above it.

  There is now **no band**: `B_fresh` is absent from the result rather than set
  to a passing value, because "we did not judge this" and "we judged it
  healthy" are different claims and the second would make the staged-age series
  look assessed for the whole period it was not. The age is still recorded,
  which is what a band will be fitted from, and setting the threshold in the
  admin panel switches the sub-check on — the mechanism is live and waiting for
  a number rather than absent. Nothing was deployed from v0.8.0, so this never
  reached an operator.

## [0.8.0] — 2026-10-12

### Added

- **A check on the composite's input staging — `layer3.input.<radar>`, nine of
  them.** Three stages sit between a radar and a composite and only the ends
  were watched. The three NEXRAD feeds hid in the middle one for eighteen days
  after a main archive reboot left `ldm` stopped — `PRODUCTS/Radar_processed/recentfiles`
  held **zero files** for KBBX/KDAX/KMUX from 2026-09-17 to ~2026-10-06 while
  the composite went on publishing from six radars instead of nine, and it
  would have been caught on the first tick.

  > **Retracted — see [Unreleased].** This entry originally led with XSCW:
  > zero files staged while `layer2.backend.XSCW` read pass with "newest volume
  > 0.5 min ago", two checks green either side of a real break. Those readings
  > are four days apart and the conjunction was never observed. XSCW was down.

  `A_staged` (anything staged at all) fails from day one; `B_fresh` is
  **warn-capped with no fail arm** until the check's own series supports a
  band — one afternoon's sample is not a distribution, and this release also
  contains the consequences of three bands that were fitted to too little.

  Three properties that are the design rather than details: a directory whose
  entries match no pattern is an **error naming our pattern**, never "nothing
  staged"; the alarm is gated on LB2 through `alarm_only_depends_on` so XSCV
  being legitimately down does not page while the reading stays recorded and
  true; and because the tree retains about an hour, "empty" is a terminal
  state and not an age, so the summary never implies a duration it cannot
  know. It also records `staged_skew_s` — what a file declares versus when it
  was written — which is the only quantity separating a stalled producer from
  one replaying old scans.

- **NEXRAD is monitored.** KBBX, KDAX and KMUX are in
  `COMPOSITE_EXPECTED_RADARS` and have staging checks. They had been excluded
  on the grounds that "the three NEXRAD directories do not exist and their
  trees hold zero files" — a true observation of an 18-day outage, recorded as
  though it were design intent. The composite owner, 2026-10-12: acquisition stopped
  when the main archive was rebooted on 2026-09-17, `ldm` never restarted, and it was fixed
  manually around 2026-10-06. Measured since: each is in the published
  composite at **720 of 720** timesteps across 2026-10-11.

  They carry **no contribution band**, rather than inheriting the X-band one.
  Over the same day NEXRAD p50 ran 597–717 s against X-band's 140–236 s, so
  the uniform band would fire on most of their healthy runs — a band of the
  wrong shape, not the wrong number, because the difference is longer volume
  scans delivered over LDM. Their ages are recorded and not judged.


- **The daily report can be built from either tier, or from the worse of
  both.** Until now it read only the radarca stages (`layer2.radar.*` /
  `layer1.product.*` were hard-coded in `digest.compute`), so every backend
  check added since LB1 was absent from the one artifact that reaches people
  who never open the dashboard. Each radar and product now carries a choice
  of three signals — `frontend` (what radarca believes), `backend` (what has
  landed on both archives) and `combined` (the less healthy of the two, per
  timestep) — set per subject, or per kind, from `/admin/digest`. Subjects can
  also be hidden from the report without touching their checks or alarms.

  With no configuration every subject resolves to its kind's default and the
  numbers are the ones the report printed before, so an existing deployment
  upgrades unchanged. The default itself is derived from `config.HAS_RADARCA`:
  on a profile with no display tier (xqpi) it is `backend`, because a
  hard-coded `frontend` default would have resolved every radar to a family
  with no rows and mailed out an empty report.

  Worth knowing when reading the output: a `combined` row's availability
  counts **timesteps, not runs**. The two tiers do not share a clock — L2 runs
  at 120 s, LB2 at 60 s — so the merge bins to 60 s and takes the worse
  reading in each bin. Counting both tiers' runs would double a combined row's
  denominator and stop it being comparable to the single-source row printed
  beside it. For a radar, `backend` means LB2 (arrival) and deliberately not
  LB3: LB3 asks whether a radar reached the composite, which would make a
  radar that arrives perfectly but is dropped from the composite read as
  partly unavailable.

- **Alarm notifications can be silenced per tier** — `settings['alarm_tiers']`,
  two switches on the same admin page. Gates **dispatch only**: a gated
  alarm still opens, still has its severity recomputed each tick, still
  appears on the timeline and still counts in the daily report, and each
  withheld message is recorded against its alarm with
  `delivery_status = "tier-disabled"`, so "what did Sentinel decide not to
  tell me, and when" stays answerable. Re-enabling does not replay the
  backlog — a deliberate quiet period that ends in a burst is the
  crying-wolf failure the hold-down exists to prevent. The gate fails open
  on every unreadable input, including an unknown stage; only an explicit
  `false` silences a tier.

  Stored under its own settings key rather than inside the digest blob: that
  blob is a reporting config, and an alerting gate living in it would mean
  that turning the morning email off changed who gets paged at 03:00.

- **`make test-db`** and the first validation test that needs Postgres
  (`validation_tests/test_digest_sources.py`). The tier merge lives in SQL, so
  a Python double would have tested a re-implementation; it builds a
  throwaway schema from a 239-timestep synthetic day and drops it again. It
  caught both bugs listed below on its first run.

### Fixed

- **A radarca outage could silence the backend tier's alarms.** Every `LB*`
  check was being given `alarm_only_depends_on = [layer0.origin.episode]` by
  `attach_episode_suppression`, whose premise — "everything except the exempt
  prefixes calls radarca" — was written before the backend tier existed. So a
  radarca slow episode suppressed alarms from checks that read both archives
  and owe the web tier nothing.

  That is backwards in the worst way available: the backend tier exists to be
  the independent witness when radarca is misbehaving, and where the two
  disagree the disagreement is the signal — so a radarca episode was exactly
  when those alarms mattered and exactly when they went quiet. It also slipped
  past the test meant to catch it, which asserted `depends_on == []` on the
  classes while the wiring happened to instances at import time. Now keyed on
  `stages.stage_tier()`, so a new backend check family is exempt by declaring
  an LB stage rather than by someone remembering a prefix list.

- **The composite's staleness guard, in this repo's own words.** The LB3 module
  docstring still said the composite "applies no staleness guard to its
  inputs". It does — a 15-minute delay check inside the composite program,
  downstream of the `ls -1rt` selection in the driver, which is why reading the
  driver alone says otherwise. Corrected in place rather than deleted, with the
  consequence stated: a run-log block proves a file was READ, which is upstream
  of that discard, and is therefore weaker evidence than the check was written
  to assume.


- **LB2 read "the UTC day just started" as "nothing is arriving".** A dated
  radar tree (`XSCR/%Y/%m/%d`) has no directory for a new day until that day's
  first volume lands, and the check read that one path and failed. Over the 25
  days to 2026-10-12 on the AQPI deployment that produced all three of
  `layer2.backend.XSCR`'s non-pass runs and 15 of `layer2.backend.fleet`'s 21,
  every one inside the first ten minutes of a UTC day. The fleet check was the
  loud one because the absence path published `SILENT` for each affected radar
  in the same tick, and several radars silent at once is precisely what it is
  built to notice — one per-radar artifact became a fleet-wide alarm. Found by
  measuring per-check RATES at 00Z against the rest of the day; the aggregate
  hourly histogram does not show it, because a genuinely dead radar
  contributes a flat baseline at every hour that swamps a few hundred
  rollover events.

  LB2 now resolves across the rollover by looking back one day. This is a
  look-back and not a grace window, and the difference is the design: a
  "don't alarm for the first N minutes" rule would blind the check to a radar
  that dies at 23:55, whereas this can never report an age YOUNGER than
  reality — today is tried first and only yields when it declares nothing at
  all, so the fallback is always a real observation time and the silence
  threshold governs at every instant. It adds no tuning constant and costs no
  read in the steady state.

  The fallback condition is "today declares nothing", which is broader than
  "the directory is missing" and deliberately so: `_newest_declared` also
  raises when a directory exists but holds no parseable filenames, which just
  after 00Z is the more common shape, and which also covers a producer whose
  filenames drift out of `RAW_VOLUME_TS_RE`. When NEITHER day resolves the
  radar really has been absent for over 24 h, so that path still publishes
  `SILENT` and the fleet still correlates on it — the amplification is cured
  at its source, not by muting the branch.

  The retry semantics are factored into `checks/helpers.first_resolvable`,
  shared with the NWM forecast-hour lookup that has the same bug at hour
  granularity. Deliberately not parameterised by a step unit: each caller
  builds its own candidate list, because the zero point is what goes wrong in
  both cases and a shared loop would hide it.

- **`_buckets` counted an errored probe as a failed minute.** Only reachable
  through the new two-level grouping, where `bad` is computed per timestep
  before the reported-status filter applies. A subject whose radarca probe was
  erroring while its backend tier reported cleanly came out at 0% availability
  instead of 100% — `error` is a fact about Sentinel, not about the radar.

- **`_subject_rows` referenced `finished_at` past the CTE that carried it**,
  so the rewritten query threw `UndefinedColumnError` on its first real call.
  The value was unused.

## [0.7.4] — 2026-10-05

Finishes the job v0.7.3 started. That release removed the clipped prose from the
collapsed radar row and claimed the expander carried the full text; it did not.

### Fixed

- **The expander truncated too, which was the entire point of it.** The detail
  row was a four-column grid — stage label, dot + source tag, summary in `1fr`,
  sparkline — with `truncate` on the summary, inside the same 330&nbsp;px rail.
  After 6.2rem of stage label, the dot, the tag and a 62&nbsp;px trace there was
  barely more room than the collapsed row had, so it clipped in the same place
  for the same reason. v0.7.3 moved the problem one click deeper rather than
  solving it: an expander exists to show what does not fit, and one that
  truncates is a quieter version of the original complaint.

  The detail row is now two lines. The first carries the stage, status dot,
  source tag and trace; the second gives the summary **the whole rail width**
  with `break-words`, so it wraps instead of clipping.

  `break-words` rather than a wider column, because these summaries put the
  threshold in parentheses at the **end** — `newest volume 23.4 min ago
  (silent limit 5 min)` — and the limit is the half a clipped line always
  loses, which is the half that says whether 23.4 is bad. The
  composite-participation line cannot be fixed by width at all: it names which
  radars *were* present, so it is long by design and only useful whole.

  The cost, stated because it is real: an expanded radar is now about twice as
  tall, so six radars with **Expand all** is a longer scroll. The
  whole-column scroll added in v0.7.1 absorbs it.

- **The two Site-rail summaries are reachable.** They still clip — these are
  one-line L0 rows, and eleven of them each wrapping to two would push the
  radars below the fold, which is what that column is for — but the full text
  is now on the row's hover title instead of nowhere. That includes the QPE
  producer row, whose summary (`DROPS PRODUCER STALLED — 5/5 folders quiet,
  oldest 15.1 h (…)`) was added in v0.7.0 with a `truncate` and has never been
  visible on a deployment without backend mounts.

## [0.7.3] — 2026-10-05

Labels, a rail that truncated, and three thresholds that were honoured but
unreachable. All four came from questions asked while reading the deployed
dashboard, which is the only way any of them would have surfaced — every one
passed the full suite.

### Fixed

- **Three LB3 thresholds were seeded and honoured but not editable.**
  `composite_contrib_warn_s`, `composite_contrib_fail_s` and
  `drops_silent_info_s` were in the threshold blob, read by the checks and
  accepted by the API — and absent from `/admin/thresholds`, so the only way
  to change one was to PATCH the endpoint by hand.

  Nothing failed, which is the whole problem: the check reads its threshold,
  the API would accept an edit, the reprocess engine would honour one, and
  there is no way to make the edit through the UI and no error to say so.
  This is the **second** occurrence — the comment above `RADAR_KEYS` records
  LB1/LB2 landing in the same state in v0.5.0 because "the column set was
  written out by hand in four spots". The globals section turned out to be a
  **fifth** hand-written list, inline in the markup one section below that
  comment.

  The globals grid now **derives** its keys from the seed, unioned with
  whatever the instance has stored, so a new backend tunable appears the
  moment the backend knows about it and a stored-but-unseeded key is still
  editable rather than stranded.

- **A split brain between the QPE producer check and its own reprocess
  handler.** The live check read `DROPS_SILENT_INFO_S` from config while
  `_reverdict_lb3` read `get_global("drops_silent_info_s")`. Editing that
  limit therefore changed **retroactive** verdicts and left live ones alone —
  two sources of truth for one threshold, disagreeing silently. The live check
  now reads the store with the config constant as its default, re-read every
  run so an edit applies without a restart.

### Changed

- **`layer3.composite.<radar>` is labelled `<radar> · composite input`**, not
  "in composite". A label must name the **aspect** being watched and never
  assert a verdict: every other label in the system names a subject ("TLS
  certificate", "Origin reachable", "XEBY · backend"), and an asserting label
  **contradicts itself on a failing row** — a red dot beside the words "in
  composite" states the opposite of the verdict. Same class of error as the
  "Overlay reconcile" label it replaced, one level further in, and it passed
  every structural rule in `test_check_labels.py`. It was found by a person
  reading the row and asking what it meant.

- **One name for the QPE producer check.** The Site rail said "QPE producer"
  while both label functions said "DROPS producer" — one check under two names
  in one app. Unified on "QPE producer" (QPE is what the script produces;
  DROPS is only where it lands), and fixed at the cause: that row now calls
  `prettyCheckLabel` instead of hardcoding a string.

- **The collapsed radar row no longer carries prose.** It rendered
  `BACKEND SILENT — newest volu…`. The information is not superfluous but the
  prose form is wrong for the width: a summary is written to be read in full —
  in an email, on the timeline, in the detail modal — and that rail is a
  quarter of the viewport, leaving room for about twenty characters. The
  result said *less* than the status dot already did and could be misread as
  the start of a filename.

  Three non-redundant signals remain, none of which can truncate: the dot
  carries severity (worst-of across the radar's checks), the sparkline carries
  magnitude against each check's own limit on a fixed 0–1 axis, and the count
  says how many readings sit behind the row. The full summary is the row's
  hover title and the expander shows every check's own words untruncated.

### Added

- **`validation_tests/test_threshold_panel_coverage.py`** — asserts the
  derivation rather than re-listing keys: no hand-written `{#each}` may drive
  a tunable section, every seeded per-radar and per-product key is in its
  declared list, every `get_global`/`get_radar` key the new checks read is
  seeded, and every threshold the LB3 reverdict reads is **also read live** —
  the assertion that would have caught the split brain above on the day it was
  introduced. It also asserts the fleet `ENTER`/`EXIT`/`DWELL` constants stay
  *deliberately* untunable, since changing them alters what "systemic" means.

- **`validation_tests/test_reprocess_lb3.py`** — exercises the handler against
  the payload shapes the checks actually emit. Being listed in
  `reverdict_stages()` only means the UI will offer the stage; a handler
  returning `None` for every row is indistinguishable from a missing one
  except that it does not report as unhandled, which is exactly how
  `_reverdict_l2` sat broken until 2026-08-26 reading a key that has never
  existed. Covers `B_fresh` moving in **both** directions, `A_included`
  surviving a `B_fresh` driven to fail, the producer's warn ceiling holding at
  absurd staleness so it cannot page retroactively, and a folder with no
  recorded age keeping its stored verdict rather than being guessed healthy.

- A **verdict-phrase guard** in `test_check_labels.py`, since none of its
  structural rules could catch a label that reads as a claim.

## [0.7.2] — 2026-10-05

Four check labels described their checks as things they are not, and an L2
reasoning trail that had never rendered. Both were found by people reading the
dashboard rather than by anything failing.

### Fixed

- **LB3 and the fleet checks were labelled as other checks entirely.** Both
  label chains — `frontend/src/lib/format.ts:prettyCheckLabel` and its mirror
  `backend/check_labels.py` — are ordered prefix-match chains, first match
  wins. A new check family whose ids sit under an existing prefix therefore
  gets labelled by the *older, broader* branch, and the result is
  **confidently wrong rather than missing**:

  | check | was | now |
  |---|---|---|
  | `layer3.composite.<radar>` | "Overlay reconcile — Cband" | `CBAND — in composite` |
  | `layer3.backend.drops` | "Overlay reconcile — Drops-Qpe" | `DROPS producer` |
  | `layer2.backend.fleet` | "radar-fleet — backend arrival" | `Radar fleet — correlation` |
  | `layer2.xband.fleet` | "Xband-Fleet" (fallthrough) | `X-band fleet — correlation` |

  The first two fell into the `layer3.` branch written for the overlay-parity
  check; "reconcile" describes nothing a participation check does. The third
  is a *correlation* verdict labelled as an arrival reading, which is the one
  thing it is not — and these strings go into emails and push payloads where
  no stage name sits beside them. Three of the four shipped in v0.7.0.

  The label deliberately does **not** change with the participation source:
  "in composite" versus "offered to composite" is carried by the summary, so
  a row does not read as a different check when the receipt fallback engages.

- **The history modal's L2 reasoning trail had never rendered.** It read
  `payload.reconcile`, a key `layer2_radar` has never emitted —
  `reprocess_engine` documents the identical mistake with identical numbers
  (0 of 231,356 L2 rows carry `reconcile`; 212,572 carry `observed`). The
  `{#if}` guard was therefore always false, so the section was *absent* rather
  than empty, which is precisely why it went unnoticed: there was nothing on
  screen to look wrong. Now reads `observed` plus the top-level `verdict`.

### Added

- **`validation_tests/test_check_labels.py`**, built around the invariant
  rather than a proxy for it. The rule is not "every family needs its own
  branch" — some are deliberately served by a generic branch with a lookup
  table behind it — but that **relying on a generic branch must be a declared
  choice**, so a new family cannot start relying on one silently. A companion
  assertion fails on a stale allowlist entry so the allowlist cannot quietly
  stop meaning anything. Negative-tested: reverting the LB3 branches trips it
  four independent ways, including the one-file-drift case, which is the
  likelier future mistake than missing both.

### Changed

- **The enumeration-site audit needs two greps, not one.** This label bug was
  the eleventh such site and the first keyed on **check-id prefix** rather
  than on stage — so the stage-shaped search that found the other ten could
  never have found it:

  ```bash
  grep -rnE "ALL_STAGES|stage ==|'L0'"                      # stage-keyed
  grep -rnE "startsWith\('layer|\.startswith\(\"layer"      # id-prefix-keyed
  ```

  The id-prefix family is larger than the two label functions:
  `sparklineMetric`, `readoutMetric`, `scheduler.py`'s `layer0.net.` handling,
  `push.py`'s L0 routing and the home page's `layer4.xband.` lookup all key
  off id prefixes. Documented in `docs/13-extending-checks.md`, which already
  said to update both label files — that step was simply skipped, and nothing
  failed.

## [0.7.1] — 2026-10-05

Follow-up to v0.7.0: one regression we caused on the AQPI deployment deploy, two
latent defects found while chasing it, and the home page's left column scrolls
as one.

Every figure below was measured by independent derivation from the filesystem
rather than by reading Sentinel's own output back — the deploy verification
that found the regression was run that way deliberately, because a check that
agrees with itself has told you nothing about whether it is right.

### Fixed

- **CBAND regressed to `fail` on the v0.7.0 deploy, and the cause was ours.**
  `LB2_FRESHNESS` is a single **global** flag, so repointing the five X-bands
  to the declared-time basis moved CBAND too — and CBAND is the one radar with
  a multi-minute publish lag (mtime − declared: p50 240 s, p90 316 s),
  invisible under `dir_mtime` and fully counted under declared time. Its
  stored `backend_silent_s` of 300 s had been tightened to mean something
  against directory mtimes, where the age read 97–155 s. Under the new basis
  the same limit is breached **71.9% of the day**: CBAND went from 2.6%
  non-pass to 91% non-pass across the deploy with the threshold unchanged.

  Resolved operationally by clearing the stored override, restoring config's
  1080 s. The stored 300 s was already marginal beforehand (10 warns in 389
  runs), so it was a tight value pushed over rather than a good one broken.

  The hazard is now documented at `RADAR_SILENT_FAIL_S`, which is where it
  would have been caught: **a threshold is only valid for the basis it was
  fitted to**, a stored override carries no record of its basis, and nothing
  in the system connects the two. Before changing a freshness basis,
  re-derive every affected radar's limit — *including the ones the change was
  not "about"*, because the flag is global even when the intent is not.
  Measure publish lag, not just cadence; lag p90 + inter-arrival p90 is the
  floor.

- **The fleet witness claimed things its verdict did not support.** The scope
  branch tested "is the witness verdict systemic", which conflated two facts
  and got both edges wrong: `CONFIG_ERROR` fell through to the healthy branch
  and would have reported *"host, NFS and clock are fine"* on a verdict that
  says nothing about any of them; and `SILENT` reported *"wider than the
  X-band path"*, so CBAND failing for a **threshold** reason read as an
  infrastructure fault — exactly what happened on 2026-10-05 while its mount
  was being read without trouble every cycle.

  The distinction that matters for localisation is whether the independent
  tree could be **read**, not whether its data was fresh: a successful read is
  what proves the host, NFS, clock and our own reads are working. Freshness is
  a separate and weaker signal. `witness_mount_readable` now carries that fact
  in the payload, separately from the freshness verdict that must not imply
  it.

- **The admin panel could not show what clearing `backend_silent_s` would
  do.** The seeder wrote only `silent_fail_s`, so the `backend_silent_s`
  column rendered its placeholder as `—` while the *check* supplied a real
  default. Clearing CBAND's override therefore gave no indication the
  effective limit would become 1080 s. Both keys are now seeded with resolved
  values. Existing deployments keep their stored blob, so the placeholder
  corrects itself only on a fresh bootstrap.

- **The LB3 receipt fallback was banded against the wrong zero point**, so it
  judged staleness ~115 s more harshly than the primary source for identical
  underlying conditions. Shipped in v0.7.0; found by measurement after the
  tag, and not reachable on a deployment without backend mounts.

  The run log references `endDateTimeScan`, which equals the composite run's
  **target** time. The receipt's only available reference is its own mtime,
  and it is written when the loops run — at processing **start**, about one
  cycle later (target `17:12:00` against `startproc 17:14:01`). Across 13
  receipt versions, receipt-derived ages ran **+102 to +148 s** above
  log-derived ages for the same radars. Against a shared 600/900 band a row
  would drift toward `warn` purely because the check fell back, with nothing
  having changed about the composite.

  `B_fresh` is now **not assessed** on the receipt. `A_included` still works
  there, because membership does not depend on a reference time. The check
  degrades to the weaker *question* rather than to a differently-calibrated
  answer to the stronger one — the same principle as the "offered to" versus
  "in composite" wording.

### Changed

- **The whole left column on the home page scrolls, not just the radar list.**
  It previously pinned the Site rows and both headers and scrolled the radars
  in a nested pane. That stopped working once a radar row could **expand**:
  the inner pane is flex-sized, so opening two or three radars left the detail
  scrolling inside a few hundred pixels while a third of the column sat fixed
  above it. One scroll region per column.

- **`secondsStarttoEnd` is confirmed an age, not a scan duration**, settled
  four ways rather than by the single-radar span argument v0.7.0 shipped with:
  `endDateTimeScan` is identical across every radar within a run (120/120), it
  equals the run's target time from the filename (120/120), the field equals
  `start - end` exactly (687/687 blocks), and — decisively — one radar across
  three consecutive runs shows an identical scan start with a value growing by
  exactly the run interval. A duration cannot grow while the scan is
  unchanged. The dual derivation and disagreement flag are kept anyway, now as
  a guard against the log format changing rather than as an open question.

- **The ~8% expected participation fire rate is 8% of (run × radar) pairs**,
  not of distinct staleness events. The same stuck file is re-blended every
  cycle until something replaces it, so one stuck file inflates the rate by
  however many cycles it survives. Corrected in the docstring, the config
  comment and the docs, and it is a further argument for the hold-down.

- **The fleet `ENTER`/`EXIT`/`DWELL` constants are measured on the arrival
  basis**, closing the last `[Q]` on them. Reconstructed from the dated
  arrival trees rather than accumulated from check history — 78,063 declared
  timestamps, five radars, 6.81 days, simulated at 60 s ticks over 9,800
  ticks. `n >= 4` never occurs, reaching the same conclusion as the
  27,917-run L2 history by different data on a different basis. `EXIT=1` is
  justified by episode structure rather than by the share. The sharper
  argument against `ENTER=2` is structural: the two-radar episodes are
  dominated by XEBY and XSCW specifically, so two-radar coincidence is two
  individually unreliable radars rather than a weak systemic signal. Sample
  size is stated rather than glossed — both `n >= 3` episodes are the same
  trio three hours apart, so this reproduces the L2 reasoning and sets a
  floor rather than fitting a distribution. `DWELL` is also worked through
  against those episodes, because 10 min exceeds the shorter one and that
  looks wrong until the timeline is written out.

## [0.7.0] — 2026-10-05

`LB2` stops measuring a downstream generator and starts measuring radar
arrival; a new `LB3` stage watches the processing in between; and the radar
rail collapses a radar's several readings onto one expandable row.

### Added

- **`LB3` — Backend Processing.** LB2 says a radar's data is landing, LB1 says
  a product is publishing, and until now nothing looked in between — so a
  product could be computed from fewer radars than it claimed with both stages
  green. On 2026-10-05 XEBY aged out of the AQPI composite between 16:16Z and
  16:44Z and nothing anywhere reported it.

  - **`layer3.composite.<radar>`** — one per radar, paging. Reads the
    composite's **own per-run log** and reports whether the radar has a block
    in the latest run (`A_included`) and how old its contribution was
    (`B_fresh`).

    `GetNetCDFdim` with real dimensions means the composite opened the file and
    read its header, so a block is evidence of **ingestion** — the check says
    "in composite", not "offered to" it. That also exposes a third state:
    a block with *no* dimensions means the composite tried this file and
    failed on it, which is worse than absence and reported as `NAMED BUT NOT
    READ`. These files are written once per run, 120 s apart, so reading the
    **second-newest** is always a complete file — the torn-read problem is
    retired rather than defended against, at the cost of ~240 s of reporting
    lag against a 900 s band.

    `secondsStarttoEnd` is used as the contribution age, but its label says
    start-minus-*end-of-scan* — a duration. The evidence that it is an age is
    that one radar reaches 64,828 s, impossible for a 4-sweep volume. Sound,
    but an inference, so the check derives an age independently and **flags a
    disagreement** rather than silently banding the wrong quantity.

    The input receipt is retained as a **fallback**, tagged in the payload
    rather than substituted silently, because it supports only the weaker
    claim. It records intent, not outcome, and carries three parsing hazards
    plus a biased torn-read window — all documented in
    `docs/07-deployment-profiles.md`.

  - **`layer3.backend.drops`** — one check, **informational and non-paging**.
    Watches the QPE producer that LB2 was pointed at by mistake. Capped at
    `warn` so it cannot auto-promote, *and* routed to a non-escalating policy
    by check id — two independent statements of one intent, because one of them
    will eventually be edited by someone unaware of the other. One check for
    the whole producer, not one per folder: the folders freeze together because
    it is one process.

- **Backend fleet correlation** (`layer2.backend.fleet`). The L2 design ported
  to the filesystem side, where it is a **stronger discriminator**: CBAND
  arrives on a different tree on a different mount, so a passing CBAND is
  positive evidence — host up, NFS serving, clock sane, our own reads working —
  and localises the fault to the X-band path. The radarca-derived check cannot
  separate "the radars stopped" from "the API we ask about them stopped". The
  home page shows the backend verdict in preference to the radarca one.

  Three scopes, and the third is not a variant of the second: `xband-path`
  (CBAND arriving), `wider-than-xband` (CBAND silent too), and `unlocalised`
  (CBAND's verdict unavailable, so the fault *cannot* be localised this cycle —
  saying otherwise would be a claim we did not earn).

  Registers only where a fleet exists. On `xqpi`, with one radar, "is 3 of 1
  silent" is unreachable, so it is declined with a stated reason rather than
  rendering a permanent skip row that reads as a broken check.

- **Grouped radar rows.** Each radar now reports through up to three checks, so
  the rail collapses them onto one expandable row showing the **worst** reading
  — and the worst reading's own summary text, so expanding never contradicts
  what the collapsed row said. Expands automatically when alerting, with manual
  collapses recorded separately so a newly-alerting radar cannot overwrite a
  deliberate choice. `Expand all` / `Collapse all` on the rail header.

  The collapsed row's sparkline plots **data arrival specifically** (LB2 where
  it exists). LB3 measures a receipt written two steps later and L2 measures
  what radarca says, so plotting whichever came first would make the trace mean
  a different thing on different rows.

- **Collapsible stage blocks on the timeline**, with `collapse all` /
  `expand all`. The Radars tab now carries five stages; scanning one of them
  meant scrolling past the others.

### Changed

- **Contribution-age bands are one uniform pair (warn 600 s / fail 900 s), not
  per radar.** The first design derived them from each radar's own silence
  limit, which is principled and does not work. Measured over 1,440 composite
  runs and 8,298 contributions, that rule is **blind on XSCR** — observed max
  403 s against a 1,080 s band, on the one radar that is never late — while
  firing on 25% of XSCW's runs. The derivation inherited a mismatch:
  `RADAR_SILENT_FAIL_S` was fitted to radarca *reporting* cadence, so building
  a composite-ingestion band on it is a borrowed figure one level removed.

  A percentile band is worse — 2x p90 hands XSCW a 36-hour limit, because its
  p90 *is* the pathology.

  The decisive argument is that **the per-radar variation is the signal**: a
  band tuned to each radar's own history silences precisely the radars that
  misbehave, encoding XSCW's 18-hour staleness as normal for XSCW. Under one
  uniform band XSCR and SSCB stay quiet because they are never stale, and
  XSWR/XSCW/XSCV are loud because they are.

  The ~8% expected fire rate measures the **missing staleness guard on
  the C-band producer host**, not this threshold: the composite applies none to its radar
  inputs, so an 18-hour-old volume gets blended into a composite reporting
  itself current. Add the guard and the tail disappears. Stated in the check's
  docstring so nobody tunes the detector instead of fixing the defect.

### Fixed

- **The fleet correlation checks reported `pass` from stale verdicts**, during
  exactly the incident they exist to characterise.

  `_publish_verdict` has one call site, at the end of the per-radar `run()`.
  The early return taken when radarca's `/api/radar-status/` is unavailable is
  the only return above it and never reaches it — so while the origin is
  unreachable, every per-radar check publishes **nothing**, every cycle. The
  verdict cache keeps the pre-outage entries forever; after the 300 s TTL the
  numerator (`_not_reporting_xband`, TTL-gated) empties while the denominator
  (`known`, raw membership) still counts five, so the skip floor does not
  trigger and the check reports `0/5 not reporting — pass`.

  About five minutes into a radarca outage the operator therefore saw **five
  red radar rows above a green fleet row** asserting nothing was systemic.
  Both fleet checks now gate the denominator by the same TTL as the numerator
  and report `skip` — no usable evidence, so assert nothing.

  !!! note "Fleet uptime has a step change at this commit, and it is the fix"
      Rows that read `pass` during a radarca outage now read `skip`. Any
      comparison of fleet uptime across this point is apples to oranges in
      that specific direction.

  Suppression is unaffected: the per-radar checks list the fleet in
  `alarm_only_depends_on` and `compute_suppression` keys on `fail`/`error`, so
  a fleet reporting `skip` where it reported `pass` suppresses nothing it did
  not suppress before. The fix cannot accidentally mute five radar alarms.
  Historical rows are also untouched — `_reverdict_l2` requires
  `payload["observed"]`, which fleet rows do not carry, so a reprocess pass
  preserves them rather than retroactively rewriting them.

- **The mobile status map coloured radar markers from `L2` alone.** Two
  consequences: on a profile with no radarca origin — `xqpi`, where FLOW is
  monitored entirely off the filesystem — every marker rendered in the `skip`
  colour on a working deployment; and on `aqpi` a radar could be silent on disk
  while radarca still claimed it was fine, and the map drew it green. Now the
  worst reading across `L2`, `LB2` and `LB3`.
- **`LB1`/`LB2` had no alert route** and fell through to the catch-all at 4h,
  so the *authoritative* filesystem-read observation repeated four times less
  often than the radarca-derived one it exists to outrank. An omission when
  those stages were added in v0.5.0, not a decision.
- **The docs FAQ stage table was missing `LB1` and `LB2` entirely**, and asked
  about "the five stages" when there were seven. Both surfaces now list all
  eight.

- **`LB2` measured the wrong thing on `aqpi`.** The five X-band checks read
  `PRODUCTS/DROPS/<folder>`, which is the **output** of `Gen_X-band_QPE.py` —
  one processing step downstream of the radar. So each check answered "is the
  QPE generator alive", not "is this radar delivering".

  On 2026-10-05 that generator stopped at 04:07 UTC and all five X-band
  checks failed for 12 hours. Three of the five radars — XSCR, XSCV and XSWR
  — were arriving within **one minute** the entire time. Measured at 16:25Z:

  | radar | raw arrival | `PRODUCTS/DROPS` |
  |---|---|---|
  | XEBY | 63.6 min | 746.1 min |
  | XSCR | 0.7 min | 747.1 min |
  | XSCV | 0.3 min | 747.1 min |
  | XSCW | 440.1 min | 746.1 min |
  | XSWR | 0.7 min | 746.1 min |

  Three false alarms out of five, and the two that were right (XEBY, XSCW)
  were right by coincidence — they read the same wrong directory as the other
  three. `RADAR_DATED_TREE` now maps each X-band to its own arrival tree.
  Directory names are not derivable from the radar id: XEBY's tree is `EBAY`.

  The DROPS producer is now unmonitored. That is a gap, not a fix, and it
  wants its own check at an informational severity rather than a return to
  gating radar health on it.

### Changed

- **`LB2_FRESHNESS` on `aqpi` moves from `dir_mtime` to `filename`**, for a
  different reason than `xqpi`'s. Not because mtime lies on these trees — it
  tracked declared time within half a minute — but because each arrival
  directory carries 126–149 **in-flight dotfiles**, and a newest-by-mtime read
  lands on one of those instead of a completed volume. The declared-time
  pattern is anchored at the start of the name, which a dotfile cannot match.
- **`RAW_VOLUME_TS_RE` is now a dict keyed by radar id**, not a single
  pattern. AQPI's two producers name files differently and nothing reconciles
  them — `aqpi.scvw-20261005-162541_...` against `AQPI.SSCB_20261005_162356.nc`.
  A single pattern fitted to the X-bands matched **0 of 295** CBAND files,
  which LB2 would have rendered as "no data directory for the current UTC day"
  against a directory holding 295 current files. `config.py` now raises at
  import if any radar in `RADAR_FOLDER` lacks a pattern, so a gap surfaces as
  the config error it is rather than once per cycle as a broken mount.

### Added

- **[Deployment profiles](07-deployment-profiles.md)** — the profile system had
  two live deployments and no documentation. Covers what a profile owns, how to
  add one, why a check is excluded by `register()` rather than by the import
  skip, and why `xqpi` cannot use file mtime.
- `SENTINEL_PROFILE` in the environment-variable reference, where it was
  missing.

### Changed

- **Every figure in `backend/profiles/xqpi.py` now carries its provenance** —
  `[M]` measured here, `[V]` reproduced here, `[Q]` taken on trust. Tagging
  made the untested set enumerable, which showed it was *exactly* the four
  thresholds that gate alarms: the interesting values had been checked and the
  load-bearing ones had not.

  Three of the four are now measured. `_FAIL_AGE_S` (1500 s) sits in a real gap
  — largest normal interval 16.0 min against smallest outage 28.0 min, over
  3,306 composite source files spanning 6 days. `RADAR_SILENT_FAIL_S` (1800 s)
  likewise, over 193 days and 496,022 arrivals: largest normal gap 25.7 min,
  smallest outage 30.8 min. Neither value changes. The recorded margin on the
  second is asymmetric — 4.3 min below, 0.8 min above — so the exposure is a
  false negative on a ~29-minute gap, which is a coverage gap rather than a
  defect given the distribution is empty there.

- **`min_png_bytes` 5000 → 2000 on the `xqpi` profile.** The check exists to
  catch a truncated write, and a truncated PNG is hundreds of bytes, while a
  legitimately *empty* frame is 8,496 B — a transparent raster still carries
  its IHDR. 5000 passed everything measured but sat only 1.7× under the
  smallest legitimate frame with no reasoning behind it. Inert today, since
  `layer1_product` does not register without an HTTP origin; AQPI made the same
  recalibration after the fact and needed a reprocess of stored verdicts.

### Fixed

- **A scope narrowing that was wrong.** The mtime hazard was recorded as
  confined to the raw volume tree, on the grounds that newest-by-mtime was the
  same *file* as newest-by-filename in the composite families. That is not a
  test for masking: a publisher re-touching only its newest frame satisfies it
  while mtime reads 1 minute against a declared timestamp 121 minutes old.

  AQPI's basis is unchanged but its justification is replaced, because it cited
  the same non-test. The discriminating measure is the per-frame offset: every
  the main archive frame is written 2.25–2.48 min after its own declared time with 0.04–0.18
  min of spread, which is a fixed publish latency and not the signature
  re-touching leaves.

  The freshness fixture gains the case it was missing — a tree where *only* the
  newest frame is re-touched — and asserts the mtime basis calls it healthy
  while the declared basis fails it.

- **A cadence figure quoted without being checked.** "max 12 min" came from the
  backend survey and was wrong (a directory glob picking up month-old orphans);
  a 28-minute gap measured directly sat thirty lines below it in the same file,
  unreconciled. `cadence_s` and the thresholds are unaffected, since those
  encode the p50 and p90, which a single outlier does not move — the figure
  that would have exposed the bad method was the one nobody was using.

- `backend/checks/__init__.py`'s wiring instructions in *Adding a check*, which
  described a single import list that no longer exists.

## [0.6.2] — 2026-10-04

The UI side of the profile work: the interface now says which deployment it is
and offers only what that deployment has. **No behavior change for AQPI** —
same name, same products, same picker, same map.

### Fixed

- **The UI called every deployment "AQPI Sentinel".** The page title, the
  navbar, the FAQ heading, the password-reset page and the mobile more-page all
  carried it literally, and two of them named `radarca.engr.colostate.edu` as
  the data source on an instance that never contacts radarca. All now read
  `/api/version` through a single memoised fetch shared with the map, so five
  call sites cost one request. `app.html` keeps its static title as the
  pre-hydration fallback, so the correct name appears once the layout mounts.

- **Alert email would have gone out signed as AQPI.** `DEFAULT_FROM_NAME` was
  the literal string; it now follows the profile's `SITE_NAME`. This is the one
  branding slip with consequences outside the browser — a recipient has no
  other way to tell two deployments apart.

- **The composite picker offered products the deployment does not publish.** It
  was a fixed list of AQPI's thirteen, so XQPI showed CoSMoS water-level layers
  and Bay Area atmospheric forecasts while two of its own four ids were missing
  from the list entirely. It is now derived from the profile's products, and in
  every case filtered to those that can be *placed* — a product with no extent
  can only draw nothing or draw it in the wrong place. A persisted selection
  the deployment cannot place is reset rather than left rendering nothing.

- **The tilt elevation control was dead on a profile with no display tier.** It
  listed FLOW's four swept elevations and could fetch none of them: its
  "Default" option comes from radarca and its numbered options from
  radar-display, both the CSU display stack. Hidden when there is no such tier,
  and the remaining label names the deployment's own data source rather than
  the literal "radarca".

- **Composite imagery could not be fetched at all without an HTTP origin.**
  Every product path went to radarca — the manifest through
  `/api/productDetail`, the frames through `/api/imageData` — so on XQPI every
  composite returned 502. `backend/fs_products` reads both off the mounted
  tree, keyed on the *same* logical source string, so the filesystem path
  inherits `_serve_source`'s LRU, archive, single-flight and negative cache
  instead of reimplementing them. Verified against the live the secondary archive tree: all
  four products resolve their manifests and return real frames.

  Paths are confined to the published root, since the source string is
  reachable from a query parameter. Frames must start with the PNG magic, so a
  half-written file is not cached and archived as valid. Reads carry the same
  5 s timeout the LB1 check uses, because a wedged NFS mount blocks a request a
  browser is waiting on rather than just stalling one check cycle.

- `product_image.png` refetched `productDetail` inline, duplicating
  `_product_steps_cached` at the cost of a second upstream call per scrubbed
  frame — and that inline call was why this one route could never read a
  filesystem manifest.

### Changed

- **XQPI's composite extent is now sourced, replacing the guess shipped in
  v0.6.1.** The composite grid carries its own CRS:
  `PRODUCTS/Composite_QPE/tmp_SRI/COMP_*.nc` is
  `PROJCS["WGS 84 / UTM zone 11N"]`, 936 × 760 cells at 250 m, naming FLOW
  alone as its input. Inverse transverse Mercator on the cell edges, derived
  independently on two sides and agreeing to sub-metre:

      W -119.5640   E -117.0000   S 33.2877   N 35.0267

  Two things identify it as the real domain rather than a plausible one: the
  grid aspect 936/760 = 1.2316 matches the PNG's 1365/1108 = 1.2319 to 0.02%,
  and the east edge falls on exactly −117.00000 because `x_max` is exactly
  500000, the zone's false easting. The provisional range-ring box was ~2.9×
  too narrow.

  Extents are now **per product**. The three QPE families deliberately get
  none: they render 1697 × 2310 against `composite_ref`'s 1365 × 1108 over the
  same underlying grid, so the renderer crops or pads and the pixel dimensions
  cannot say which. Giving them `composite_ref`'s box would place three
  products from a fourth's geometry.

  Noted beside the constant: a UTM-aligned grid is a trapezoid in lat/lon, so
  the west edge runs −119.51279 south to −119.56403 north — about 4.7 km of
  skew baked into an axis-aligned overlay. Acceptable over 234 km, and recorded
  so it is not chased as a bug.

### Notes for operators

- No migration, no new environment variable.
- **XQPI's picker will show one product, Reflectivity**, until the QPE families'
  geometry is known.
- An XQPI deployment should expect LB1 to alarm on the three QPE families
  immediately: at the time of the pre-release check they had not published
  since 23:54 while `composite_ref` was current, roughly 1 h 44 m past a
  25-minute threshold. That is the monitoring working on a real publisher gap.

## [0.6.1] — 2026-10-04

Everything v0.6.0 got wrong about running a second profile, found by standing
one up. **No behavior change for AQPI** — every fix is either inert there or
restores something that was already true.

### Fixed

- **`SENTINEL_PROFILE` never reached the container.** v0.6.0 documented it in
  `ops/.env.prod.example`, complete with a note that an unknown value refuses
  to boot, and wired it into neither compose file. Neither has an `env_file:`,
  so `--env-file` supplies `${...}` interpolation only and a variable reaches
  the process solely by being named in an `environment:` block. Setting the
  documented knob did nothing.

  Harmless for AQPI, which wants the default anyway. For XQPI it failed in the
  worst direction: the stack starts clean, passes its health checks, and
  monitors AQPI's product list against a secondary archive mount, so every check reports
  missing products and it reads as a broken XQPI rather than a misconfigured
  one.

  `test_compose_parity` could not have caught it — it compares the two compose
  files to each other, and the variable was missing from both. It now asserts
  against `ops/.env.prod.example` instead, which is what an operator actually
  reads: every documented knob must be named in some service's environment or
  sit in an explicit allowlist of interpolation-only variables, checked in both
  directions.

- **Two radarca checks registered on a profile with no radarca.**
  `layer2.radar.FLOW` asked radarca about a radar it has never heard of, and
  `layer2.xband.fleet` correlated a fleet that does not exist there. The live
  XQPI instance served 11 checks where the test measured 9.

  `checks/__init__` skipped the module, but `prewarm.py` imports it at module
  scope for one constant, which executes its registrations regardless — and
  loads even with `SENTINEL_PREWARM_ENABLED=0`, because the import sits outside
  the guard. "This module is not imported" is a property of the whole import
  graph, not of the gate, so it was never a guarantee.

  `registry.register()` now refuses a check whose defining module is
  radarca-only when `HAS_RADARCA` is false — one check in the one place every
  check must pass through. Declined checks are recorded in `registry.DECLINED`
  rather than vanishing, so "why is this check missing" has an answer. The
  module list is now canonical in `config.RADARCA_ONLY_MODULES`; the profile no
  longer restates it.

  The test's probe imported `backend.checks` alone — a module graph the
  application never runs in. It now imports `prewarm` and `api.app`, and
  asserts the registry *actively declined* those checks rather than merely
  never having seen them.

- **`/api/radars/meta` served AQPI's nine Bay Area radars on every profile**,
  with `folder=None` throughout and no FLOW at all. A profile that supplies its
  own radar table now replaces it wholesale rather than adding to it.

- `CheckMeta`'s documentation still called the source tag `"TRIN"`.

### Added

- **The profile is served over `/api/version`** — `profile`, `site_name`,
  `has_radarca`, `home_view`, `map_overlays`, `comp_extent`. It previously did
  not exist outside the backend, so the frontend could not adapt even in
  principle: branding, radar metadata and map extents were each hard-coded to
  AQPI independently.

- **FLOW's radar geography**, derived from its own volume headers rather than
  sourced second-hand. It is X-band: `TxFrequency` 9.3993 GHz gives λ = 3.19 cm,
  and the antenna agrees independently — `AntennaBeamwidth` 1.4° implies a
  1.59 m dish at that wavelength while `AntennaGain` 42.0 dB implies 1.65 m,
  which only reconcile at X. Range is 40,346 m, from `StartRange` −113.657 m
  plus 675 × `GateWidth` 59.941 m; both are per-radial variables in
  millimetres, not global attributes.

### Changed

- **The map opens over the radars the deployment actually has.** XQPI watches
  one radar in Pasadena, 375 km outside both AQPI extents, and the map opened
  on the Bay Area with its only radar off-screen. The home view is profile
  data, deliberately not derived from the radar list — fitting AQPI's nine
  radars plus their rings centres ~85 km north-east of the view it has always
  opened at, dragged by the three 100 km NEXRADs.

- **Regional overlays are declared per profile.** Watersheds, reservoirs and
  stream gauges are all Northern California — two static files literally named
  `*-norcal`, one feed served through radarca. Their toggles are hidden where
  the deployment has no data for them, and a persisted toggle for an absent
  overlay is cleared rather than left fetching the wrong region.

- **XQPI composites are placed on a provisional extent.** The publisher
  supplies no bounds — no worldfile, nothing in the manifests, and the rasters
  are fully transparent with no coastline to register against — so the box is
  an assumption: that a one-radar composite covers that radar's coverage,
  taken as the bounding box of FLOW's range ring.

  It may be wrong. XQPI's `qpe_15min` is byte-identical in size to AQPI's
  `rain15min`, and at AQPI's ~144 m/px that implies a 244 × 332 km regional
  domain in which FLOW would fill a third of the width. So the provisional
  status travels as data all the way to a marker on the map, because a placed
  overlay is pixel-for-pixel as convincing as a surveyed one and a QPE layer
  off by kilometres attributes rainfall to the wrong watershed.

### Notes for operators

- **No migration and no new environment variable.** `SENTINEL_PROFILE` already
  existed in `ops/.env.prod.example`; it now actually takes effect, which is
  the point of this release.
- An AQPI deployment that upgrades gets no visible change: same 63 checks, same
  map, same radar list, same home view.

## [0.6.0] — 2026-10-04

Theme: **a second deployment profile.** the project owner asked for an "XQPI
Sentinel" watching the FLOW radar at JPL. One image now serves both networks,
selected by `SENTINEL_PROFILE`. Every existing deployment is unchanged — the
default is AQPI, and the AQPI registry is byte-identical before and after.

### Added

- **`SENTINEL_PROFILE` selects which radar network an instance watches.**
  Unset or `aqpi` keeps everything as it was. `xqpi` watches FLOW, published to
  the secondary archive.

  This is not a config fork, because FLOW differs in the way that matters most:
  nothing serves it over HTTP. There is no radarca in front of it. So roughly
  two thirds of the check stack has no subject under XQPI, and a check with no
  subject does not go quiet — it fails every cycle, forever, and L0 failures
  cascade-suppress the backend checks that *are* working.

  `backend/checks/__init__.py` therefore splits into `_ALWAYS` and `_RADARCA`,
  and the radarca-only list lives in the profile and is asserted against the
  registry's own copy so the two cannot drift. Two radarca checks sit in
  modules that must stay importable regardless of profile
  (`layer0_episode` exports `attach_episode_suppression`), so their
  registrations are gated on a new `config.HAS_RADARCA` in place. Phrased as a
  capability rather than a profile-name comparison, so a third profile has to
  state its answer instead of inheriting one by omission.

  An unrecognised value raises at import rather than falling back to AQPI. An
  instance quietly watching the wrong radar network is worse than one that will
  not start.

- **Published-tree layout is profile data.** The two trees do not share one.
  The main archive nests products under `realtime/product_images/`; the secondary archive's XQPI tree puts
  them directly under `PRODUCT_IMAGES/`, and FLOW's volumes are
  date-partitioned (UTC) where AQPI's are flat under `PRODUCTS/DROPS`. Carrying
  the wrong prefix over does not raise — every LB check reports a missing
  directory, which reads as an outage rather than a misconfiguration.

### Changed

- **XQPI derives freshness from the observation time the data declares, not
  from mtime.** A root gzip sweep walks the secondary archive daily around
  07:25 UTC and rewrites files, so mtime there does not mean "when this
  observation happened". Verified on the host: the last file of `2026/09/25`
  and of `2026/09/30` both carry mtime `2026-10-03 01:25` local — the same
  instant five days apart — against an extension mix of 2,880 `.netcdf.gz` to
  4–9 `.netcdf` per day. The sweep touches the current day's directory too.

  A check reading mtime therefore reports `pass` for up to its whole threshold
  window after each sweep, whether or not FLOW is producing: a false negative
  in the one direction monitoring must never fail, recurring daily.

  `LB2` now reads the volume filename, `LB1` the manifest's per-step timestamp
  — which also sidesteps the orphans the publisher never reclaims (26 image
  files against a manifest of 14–15 on `qpe_15min`). Directory litter is
  excluded by the leading dot rather than by failing to parse a timestamp:
  gzip leaves temp files whose names embed a real, parseable observation time
  (nine of them observed for a single source volume inside a 30 ms window),
  and an NFS silly-rename carries no timestamp at all, so nothing narrower
  catches both.

  **AQPI is deliberately unchanged**, and that is the more consequential half.
  Every sampled the main archive directory has newest-by-mtime equal to newest-by-filename,
  with no dotfiles and no compression pass; and the `DROPS` tree is too
  heterogeneous for a filename basis, since `ebay` holds flat `.drops` files
  while `scvw` holds a nested `2026/` directory. Switching it would have been a
  behavior change on a live deployment to fix a defect its tree does not have.

- **The timeline separates pair groups.** Consecutive pairs ran together —
  identical 1px rules down the grid with nothing saying which two rows measured
  the same target. The last row of each group now carries a 3px rule. Done as a
  border rather than a margin or a gap row because the cells are `border-box`
  with an explicit height, so the rule grows into the row and costs no vertical
  space; `pairRows` had declined a header row for that same reason, and a
  separator that reintroduced the height would have given it back.

- **Mobile pairs the backend readings instead of giving them their own cards.**
  Mobile had not tracked the previous three releases. It rendered `LB1`/`LB2`
  as separate cards, putting the two readings of one product in different
  places on the surface where scrolling costs most — the same complaint that
  produced the paired desktop rails in v0.5.4, left unfixed here. No row said
  which tree it read, so two rows could show the same target with no way to
  tell the main archive from the secondary archive.

  A backend stage now folds into the stage it mirrors, indented under its
  primary with a left rule and the source tag. Card headers count what the card
  shows. The collapsed "problems only" filter operates on the group rather than
  the row, because per-row it could leave a backend row indented under nothing.

  The mobile uptime grid is transposed (columns are checks), so pairing there
  is column adjacency: columns order by target first — sorting by id had
  clustered every `layer1.backend.*` before every `layer1.product.*` — and
  `LB2` folds into the `L2` group. Paired column headers now carry the source
  tag; without it a paired target rendered two identical headers side by side.

- **The pairing rule moved to `$lib/pairing`,** shared by all three surfaces,
  for the same reason `$lib/timelineFill` is shared. Each had grown its own
  copy. `endsPairGroup` is exported too, so the separator predicate is shared
  and not just the ordering.

### Fixed

- `CheckMeta`'s documentation still described the source tag as `"TRIN"`; it has
  been `"TR"` since v0.5.6.

### Notes for operators

- **No migration, no new required env var.** `SENTINEL_PROFILE` is optional and
  defaults to `aqpi`; see `ops/.env.prod.example`.
- The `xqpi` profile is config- and check-complete but not yet deployed: it
  still needs the filesystem fetcher for map imagery, Southern California
  georeferencing, and its own compose bind. Nothing about it affects an AQPI
  instance.

## [0.5.6] — 2026-10-03

### Changed

- **The timeline puts a target's two readings on adjacent rows.** Rows group by
  stage, so the Products tab drew all thirteen `L1` rows and then all thirteen
  `LB1` rows — a product and its backend reading ended up about thirteen rows
  apart, and the one thing the pair exists to show, the two sources
  disagreeing, could not be seen at all.

  A backend stage no longer gets a block of its own; it is interleaved with the
  stage it mirrors. The radarca row names the target and tags itself `RC`, and
  the backend row sits beneath it, indented, carrying only its source.

  Not a group header plus two subrows: on a grid people scroll that is 39 rows
  where there were 26, thirteen of them drawing no cells. Naming the target
  once on the first row of its pair costs nothing — the tab is exactly as tall
  as before. Deployments without the mount pair nothing and are unchanged, and
  the feeds with no backend counterpart (vectors, streams, map overlays, image
  QC) stay flat rows.

### Fixed

- **Every backend row carried the main tree's label, which is false for CBAND.** It reads
  its own tree, the reason `SENTINEL_SSCB_ROOT` is a separate setting pointing at a
  separate mount. `/api/checks` served nothing that distinguished a share, so
  the dashboard guessed and was wrong for one radar in six; the timeline hedged
  it as "the main archive / the secondary archive", which is never both and never says which.

  Each backend-reading check now declares `source_label` and `source_tag`, and
  the UI uses what the check that did the reading says. The tag is exactly two
  characters by constraint, not coincidence: it sits between the status dot and
  the sparkline in the home rails, so its width decides where every trace in
  that column begins.

## [0.5.5] — 2026-10-03

### Fixed

- **The X-band fleet correlation check had never suppressed a single alarm.**
  Across its entire recorded history — 27,917 runs, 2026-08-25 to 2026-10-03 —
  `layer2.xband.fleet` appears zero times in `suppressed_by`, despite that
  being the only reason it exists.

  2026-09-17 shows why. Three radars dropped together at 16:09; their alarms
  opened at 16:12, 16:14 and 16:15 after the 5-minute hold-down. The fleet
  count sat at 3 throughout and never reached the required 4, so the check
  reported `pass` — correctly by its own rule — and three pages went out for
  what the correlation evidence calls one upstream event.

  Two changes, both measured against that history: the bar drops to **3 of 5**
  (the count is ≥4 on 0.8% of ticks and ≥3 on 1.0%, so this is a small
  widening, and it covers the 2026-09-17 case where ≥4 cannot at any dwell),
  and the verdict now **latches** — it holds until the count falls to 1 and
  for at least 10 minutes regardless. The latch matters because suppression is
  only consulted when an alarm *opens*, one hold-down after the radar started
  failing; a verdict that flaps inside that window is invisible to exactly the
  alarms it exists to suppress.

### Changed

- **The fleet row is no longer a row in the Radars rail.** It is a verdict
  *about* the rail, not a member of it: it rendered as a seventh radar with a
  UP/DOWN word, an empty sparkline (it counts radars, so it records no
  `headroom`), no image-QC dot, and a `xband-fleet` target that truncated to
  `xband-…` — and it made the rail read 5/7 when there are six radars. It now
  renders as a banner above the list, and only while it has something to say.

## [0.5.4] — 2026-10-03

### Changed

- **The home-page rails pair each target's two sources on one row.** With the
  backend tree mounted, a radar or product is one row carrying two readings —
  `FS` (the filesystem, or `CB` for CBAND) and `RC` (RadarCA, the scraped
  upstream) — each tagged where it sits, under spelled-out column headers.
  Previously the two were separate rows sorted together, which rendered
  `XEBY` immediately above `XEBY · backend` and read as a duplicate.

  The tag is on the trace rather than only in a header because a header is
  gone the moment the rail scrolls, and gone again in a screenshot of three
  rows.

- **Sparklines plot `headroom` on a fixed 0..1 axis** instead of each family
  plotting a different metric autoscaled to its own window.

  Autoscaling rescaled every trace to fill its box, which erased the
  distinction the sparkline exists to draw. Measured, in a 16 px box: a
  perfectly steady series and one with *no samples at all* both rendered flat
  on the baseline, identical pixel for pixel; and a series wobbling 2% drew
  the same full-height zigzag as one swinging 6x. A radar 85% of the way to
  its silence limit looked indistinguishable from a healthy one.

  `headroom` is the fraction of a check's freshness budget still unspent,
  recorded by every plotted family against the *same* threshold its verdict
  uses, so the trace reaches the floor exactly where the row turns red. The
  radarca and backend radar checks divide by the same per-radar
  `silent_fail_s`, which is what makes the two columns comparable: a
  divergence between the traces is the two sources disagreeing, not two
  scales disagreeing. A dashed rule marks the warn boundary.

  The image count is no longer the trace. It is still recorded, and the
  sparkline's trailing `N/h` label still shows sample flow.

### Added

- **The rails adapt to which trees a deployment mounts**, read from
  `/api/checks` rather than from the rollup — the catalog answers before the
  first run lands, so the layout does not flash its one-column form on every
  first paint. No mount means one column and no tags; CBAND without
  `SENTINEL_SSCB_ROOT`, and the vector/stream feeds that have no backend
  counterpart, say *not mounted* rather than leaving a blank cell that reads
  as a failure.

- `validation_tests/js/run_sparkline_geometry.mjs` and
  `validation_tests/test_sparkline_metric.py`. The first pins the scaling
  arithmetic — including the old autoscale behaviour, so the regression has a
  name. The second walks the check registry and fails if a family the
  dashboard plots does not record the metric it asks for; that mismatch is
  silent at runtime, since the rail receives an empty array and draws an
  empty cell. It is how `LB1`/`LB2` shipped with no sparkline in v0.5.0.

- `validation_tests/test_backend_checks.py` and
  `validation_tests/test_reprocess_stage_coverage.py` — the `LB1`/`LB2` checks
  shipped in v0.5.0 with no tests, and each of the three patch releases that
  same day fixed something a test would have caught in seconds.

- The FAQ now lists the `LB` stages and says why they sit outside the
  dependency chain: radarca being down tells you nothing about whether a
  product exists, and that independence is the point.

### Fixed

- **Threshold reprocessing silently skipped any stage it had no branch for.**
  The engine dispatched on stage through an if/elif chain; anything unmatched
  fell through to `continue`, so a job could report success having evaluated
  rows and changed nothing, with no counter and no warning. Dispatch now goes
  through a registry, and stages the engine cannot handle are counted and
  named in the job result instead of being dropped.

  This was observable in production: a reprocess run on 2026-10-03 included
  `LB1` and `LB2` in its stage list and did nothing for them, reporting
  nothing.

- **The Radars rail did not scroll**, while the Products rail did — a flex
  child defaults to `min-height: auto` and will not shrink below its content.

- **Backend rows in the Radars rail rendered as duplicate radar IDs** —
  `XEBY` directly above `XEBY` — because the rail printed the raw target
  while merging two stages. (Superseded within this release by the paired
  layout above, which names each radar once.)

- **The backend checks' sparklines fetched no series at all.** The store
  enumerated stages `L1` and `L2` by hand to decide what to fetch, so `LB2`
  was absent and `LB1` was excluded twice. Those rows drew an empty cell
  while their samples sat in `metric_samples`. That was the ninth hand-rolled
  stage enumeration; v0.5.1 found eight, all in `.svelte` files, and this one
  was in a store.

- **`test_compose_parity` had been red since v0.5.0** (an unupdated mount
  literal) and `test_retention_offload` reported a skip as a failure on every
  run, because `sys.exit(str)` exits 1. Two permanently-red tests train you
  to read past the suite's output, which is how the first one went unnoticed.

- **The products rail's age readout would have gone permanently blank.** It
  came along for free while the sparkline plotted `age_s`; once the trace
  became `headroom`, nothing fetched `age_s`. The store now fetches the union
  of what is drawn and what is printed (`readoutMetric`), and the coverage
  test asserts every metric a rail prints is one something fetches.

## [0.5.3] — 2026-10-03

### Fixed

- **Threshold reprocessing silently skipped `LB1` / `LB2` rows.** The engine
  dispatches on stage and had branches for `L1`, `L2` and `L4-T1T2` only; anything
  else fell through to `continue`. A reprocess job therefore reported success having
  evaluated nothing — the same failure mode the `_reverdict_l2` docstring records
  from 2026-08-26, for the same reason.

  `_reverdict_lb1` and `_reverdict_lb2` now re-apply the current
  `backend_max_age_s` / `backend_silent_s` to a stored observation.

- **Backend checks now record `age_s` in the payload, not only in metrics.**
  `check_runs` stores `payload` but not `metrics` (those go to `metric_samples`), and
  the reprocess engine reads only `check_runs` — so the observation it needed was not
  reachable. **Rows written before 0.5.3 carry no `age_s` and cannot be reprocessed**;
  they are skipped rather than guessed at.

- **Four more places that enumerated stages by hand**, found by auditing every
  `stage ==` / stage-literal in both codebases rather than waiting to trip over them:
  the reprocess stage selector (which offered three stages the engine could handle and
  none of the new ones), the timeline's product-category subgrouping, the home page's
  Radars and Products sections, and a duplicated stage→label map in the report-export
  modal that now delegates to the canonical one.

### Changed

- **The home page shows backend and radarca rows together.** `L2 + LB2` under Radars,
  `L1 + LB1` under Products, sorted by target so the two views of the same thing are
  adjacent and `prettyCheckLabel` distinguishes them. This is the comparison the
  backend-primary rollout depends on, and the home page is where it is most useful.


## [0.5.2] — 2026-10-03

### Added

- **`backend_max_age_s` and `backend_silent_s` are editable in `/admin/thresholds`.**
  The `LB1`/`LB2` checks read these through the normal threshold machinery, and the API
  accepted them from the start — but the admin tables wrote their column sets out by
  hand, so neither key appeared and tuning meant hand-crafting a `PUT`. Both tables now
  derive their columns from a single `PRODUCT_KEYS` / `RADAR_KEYS` list, the same
  approach `ALL_STAGES` took in v0.5.1.

### Changed

- `_validate_thresholds` type-checks the two new keys (positive number for
  `backend_silent_s`, number for `backend_max_age_s`) rather than passing them through
  unvalidated.


## [0.5.1] — 2026-10-03

### Fixed

- **`LB2` radar checks crashed on every run.** `_special_trees()` called `.rstrip("/")`
  on `SETTINGS.sscb_root`, which `config._opt_path()` returns as a `Path` — and `Path`
  has no `rstrip`. Every `layer2.backend.*` run raised `AttributeError` immediately.
  Now `str()`-converted first.

- **The new `LB1` / `LB2` stages were invisible across most of the UI.** v0.5.0 added
  them to the stage *label* lookups but not to the eight separate hard-coded stage
  *enumerations*, so the checks registered and ran while being silently dropped from the
  timeline, history, mobile history, mobile uptime rollups, report export, the silence
  matcher and the admin alert-route picker.

  Two of those were worse than cosmetic: an `LB` alarm could not be silenced from the UI,
  and `LB` routes could not be configured from the admin page.

### Changed

- **One canonical stage list.** `ALL_STAGES` and `stageOptions()` are now exported from
  `frontend/src/lib/format.ts`, and every enumeration derives from them. Eight copies of
  `['L0','L1','L2','L3','L4-T1T2']` is exactly why seven of them were missed; adding a
  stage is now a one-line change in one file.

  Backend stages are ordered immediately after the radarca stage they correspond to
  (`L0, L1, LB1, L2, LB2, L3, L4-T1T2`), so the two views of the same thing are adjacent
  wherever stages are listed. The timeline's Products tab now covers `L1 + LB1` and its
  Radars tab `L2 + LB2 + L3 + L4-T1T2`, which is the side-by-side comparison the
  backend-vs-radarca rollout depends on.

- `m/history`'s stage filter now uses the shared labels, so "Products" there reads
  "Product Freshness" as it does everywhere else.


## [0.5.0] — 2026-10-03

### Added

- **Backend product and radar checks — stages `LB1` and `LB2`.** Until now every
  product and radar verdict was derived from `radarca`'s API, which conflates two
  different failures: the product not being *produced*, and the display tier not
  *showing* it. Operators repeatedly reported "Sentinel says X, but when I checked
  the products in the main archive…", and when the two disagree the main archive is ground truth — so each
  disagreement cost Sentinel credibility.

  The new checks read the published files directly over the monitoring host's
  existing read-only NFS mounts of both archives, and are therefore unaffected by
  anything wrong with radarca. `LB1` covers the 13 products; `LB2` covers the six
  radars, including the C-band tree on the secondary archive which does not live under the DROPS
  tree with the five X-bands.

  They are a **third family of checks, not a modification of the existing two.**
  `layer1_product.py` and `layer2_radar.py` are untouched. Because the new checks
  carry their own stages, which family pages and which is informational is decided
  entirely in `alerts.yaml` routing — reversible with `POST /api/alerts/reload`, no
  redeploy. The same reason `layer4_image` is its own stage rather than a flag on
  the radar checks.

  **Gated on `SENTINEL_BACKEND_ROOT`.** Unset, the checks are never registered, so a
  deployment that cannot reach the shares — a dev instance with no VPN — runs an
  identical image with no new checks and nothing to explain away. The bind mounts
  default to empty named volumes and are `:ro`, so Sentinel cannot modify what it
  monitors.

  Every filesystem read is wrapped in a 5-second timeout and reports `error` rather
  than `fail` on expiry. A hung NFS mount is a failure mode Sentinel has not had
  before — every prior check is HTTP with its own timeout — and without this one
  wedged mount would stall the scheduler.

### Changed

- `backend/config.py` gains `backend_root` and `sscb_root`, both `None` when unset.
- `backend/stages.py` and `frontend/src/lib/format.ts` gain `LB1` / `LB2` labels.
  Unknown stages already fall through to their raw ID, so this is cosmetic.
- `ops/docker-compose.{prod,ghcr}.yml` gain the two read-only mounts, following the
  existing `SENTINEL_BACKUP_HOST_PATH` idiom: an env-parameterised host path that
  defaults to an empty named volume.


## [0.4.13] — 2026-09-30

### Added

- **Acknowledge an alarm from the alert email.** The escalation ladder is the
  answer to "did anyone see this", and an ack is what stops it early — but
  only if acking costs less than ignoring the mail. It previously meant
  opening the dashboard and logging in, so at 02:00 nobody did and every rung
  ran to completion. `ack_tokens` had been in `schema.sql` since May with no
  code referencing it; this fills it in.

  `GET` is read-only and renders a confirmation button; the button `POST`s.
  That split is the security design, not ceremony: Outlook Safe Links,
  Gmail's proxy and DLP scanners all follow URLs in mail before a human reads
  the message, so a `GET` that acknowledged on sight would be claimed by a
  scanner seconds after delivery — silently cancelling the remaining rungs,
  which is exactly the failure the rungs exist to prevent.

  Tokens are 256 bits of urandom, expire after 7 days, and authorise nothing
  but acking their one alarm. Single-use is enforced in the `UPDATE`'s `WHERE`
  clause, so two taps race in Postgres and one wins. The page is plain HTML
  with no SPA, session or JavaScript — it is what someone opens on a phone at
  02:00.

  Because the ack goes through `store.ack_alarm` it picks up the
  `severity_at_ack` / `status_at_ack` baseline from v0.4.11, so a link-ack
  still lapses if the condition worsens. It quiets the reminders; it does not
  blind you.

### Changed

- **Alert emails now go out as one message per address** rather than one
  message addressed to everyone. Ack tokens are issued per recipient so an
  acknowledgement records *who* made it; a shared link can only ever report
  that "someone" acknowledged. Delivery failure is per-address — one bad
  mailbox is logged and does not silence the other recipients.

- `ack_tokens` gains a nullable `recipient` column via the existing
  idempotent `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` pattern. Tokens
  predating it read back as unattributed acks and still work.

### Fixed

- **Documentation described two routing fields that do not work.**
  `count_of_targets_failing` counts siblings in `ctx["open_alarms"]`, which
  `_process` always passes as an empty list, so any `>=N` with N≥1 never
  matches and the route silently never fires. `group_by` is accepted and
  stored but referenced nowhere in the engine or the sinks — the admin guide
  claimed it "collapses a flapping product to one email rather than three".
  Both are now marked non-functional. A documented feature that silently does
  nothing is worse than an absent one: it gets configured and then trusted.

- **`16-alarm-engine.md` still described the pre-v0.4.11 ack ordering**,
  stating that `_process` checks `is_acked` *before* resolving a route. That
  changed deliberately in v0.4.11 — checking first froze an acked alarm's
  severity for life — and the doc was not updated at the time. It now also
  covers suppression re-evaluation, the severity ratchet, and ack
  lapse-on-worsening.

- Sub-check naming brought in line with v0.4.11's `B_nonempty` split across
  the severity audit, `ARCHITECTURE.md` and the porting guide; `03-administration.md`
  documents the per-route hold-down added in v0.4.12, with the measured
  numbers behind the tuning advice; `SENTINEL_PUBLIC_URL` now notes that it
  gates the ack link as well as the dashboard link; and troubleshooting gains
  "an alarm is open but no email went out", walking the six silent causes,
  plus the case where a receiver holds an address nobody owns — which cost a
  colleague all 26 of one night's alerts while every one logged as `sent`.

## [0.4.12] — 2026-09-30

### Fixed

- **The alert-routing editor silently erased per-route hold-downs on save.**
  `/admin/alerts` is a form builder, not a text editor: saving discards the
  stored config and rebuilds each route from form state. `buildConfig()` wrote
  `match`, `policy`, `when`, `severity_floor`, `repeat_interval` and
  `group_by` — but not `hold_down`, which the backend honors per route and
  which the editor never rendered. The string appeared zero times in the page.
  Opening the page and clicking Save therefore reset every per-route hold-down
  to the global default, with no error and no warning; the config saved and
  looked correct.

  Measured against the 14 days to 2026-09-30, that is the difference between
  104 and 136 alert emails — and the 32 that return are precisely the flappers
  the thresholds exist to remove, including an XEBY alarm that opened and
  self-resolved inside 12 minutes, two minutes after its page went out.

  The field is now present across all five touchpoints `repeat_interval`
  already had (type, load, `buildConfig()`, new-route default, editor control),
  labelled "only after it lasts", with the global value in the placeholder so a
  blank field reads as "inherit" rather than "none".

### Added

- `validation_tests/js/test_route_config_roundtrip.mjs` — asserts that every
  non-UI field on the `Route` interface is both read by the load path and
  written by `buildConfig()`. That function lives inline in the `.svelte` and
  cannot be imported the way the other js tests import `$lib` modules, and the
  defect class is a field being *absent*, so the assertion is source-level.
  Verified against the original bug: removing the emit line fails exactly one
  assertion, and restoring it passes.

- **The GitHub Release is now cut by CI, not by hand.**
  `.github/workflows/release.yml` fires on a `vX.Y.Z` tag push and
  publishes the Release with the annotated tag's subject as the title and
  that version's `CHANGELOG.md` section as the body. Creating the Release
  had been a manual step marked "optional but recommended" that also
  required hand-editing the notes after the fact, and it lapsed after
  v0.4.3: tags and GHCR images kept publishing while the Releases page
  named v0.4.3 as latest for six days, through v0.4.11. The job fails
  loudly if the CHANGELOG has no section for the tag, rather than
  publishing an empty release, and re-running it on an existing tag
  refreshes the notes instead of erroring. Releases for v0.4.4 .. v0.4.11
  were backfilled from the CHANGELOG.

## [0.4.11] — 2026-09-15

Root-cause work on the 2026-09-13/14 upstream incident turned up seven
Sentinel defects that let an 11h 47m data outage and a 14h 06m publisher
stall pass with zero notifications and a daily report that understated both
by roughly an order of magnitude. This release fixes all seven, and widens
the one threshold whose false alarms had trained the reflex that silenced
them.

### Fixed

- **The daily report stated a condition it had not checked.** `describe()`
  hardcoded the word "stale" for every product `warn` episode regardless of
  which sub-check warned, so the 2026-09-15 briefing told ten recipients that
  `fcst_temp` was "stale 2h 59m" — for data whose newest timestamp was five
  days *ahead* of wall clock. The warns were manifest-ordering parity
  defects. The sentence now names the sub-checks that actually warned, with a
  raw-key fallback for anything unmapped: an unfamiliar sub-check prints its
  own name, which is ugly but never wrong. Radars emit no `sub_status` map
  and keep the generic word rather than acquiring a specific one that would
  be false.

- **An outage already running when the report window opened was printed at
  its clipped length, as though that were the whole thing.** `comp_now`'s
  14h 06m stall (01:26 → 15:32 UTC) rendered as "one outage, 2h 26m" because
  the window opened at 13:05; `qpe_1hr`'s 11h 47m outage rendered as "1h
  04m". Both figures were arithmetically exact and gave a false impression.
  Such episodes now print as a floor with the last known-good time — `one
  outage, ≥ 2h 26m · last healthy 01:25 UTC 09-14, before this window`. The
  clipped number is deliberately *not* replaced by the true length, because
  the report's own header says it covers 24 hours. A one-run clipped episode
  is also promoted out of the blip counters: a 14-hour outage whose tail
  lands on a single check is an outage, not a "brief interruption".

- **Cascade suppression never expired.** `suppressed_by` was computed once at
  alarm-open and thereafter only read. Four product alarms opened
  2026-09-13 21:40 attributed to `layer0.origin.episode` — correct at that
  minute. The origin episode passed; the products did not, and went on to
  serve an empty manifest from 02:22 to 14:10 the next day. The stale
  attribution held all four silent for 17h 30m. Suppression is now
  re-evaluated every tick against a per-tick status snapshot: cleared when
  the named cause recovers, re-stamped when a different ancestor is failing,
  and left exactly as it was when no snapshot is available.

- **Alarm severity was a property of the first bad sample, not of the
  condition.** `compute_severity` read `status_at_open` and nothing else, and
  warn-opened alarms were explicitly excluded from duration promotion.
  `qpe_1hr` opened on an `E_step_count` warn, went to a hard fail four hours
  later, and served no data for twelve hours — at severity `info` throughout.
  An alarm that opened on a warn could never escalate however far the thing
  fell afterwards, which is exactly the shape a progressively degrading
  upstream produces. Severity is now the worse of open-time and current
  status, duration promotion fires if either is `fail`/`error`, and the
  result is ratcheted so it rises with the condition and falls only when the
  alarm closes.

- **Acknowledgement froze everything, not just the paging.** `is_acked`
  returned before route matching and before severity computation, so acking
  an alarm pinned its severity for life and silenced it unconditionally. One
  bulk ack at 2026-09-14 04:00:38 covered five alarms including a nowcast
  that had stopped publishing ninety minutes earlier and would not resume for
  another eleven hours. The ack check now runs after severity, and consults a
  baseline: `ack_alarm` records `severity_at_ack` and `status_at_ack`, and
  the ack lapses when either rises. Acking the degraded thing no longer means
  going deaf to what it becomes.

- **An empty manifest and a malformed one shared one nameless verdict.**
  Both returned the summary `empty/malformed steps` with no sub-check list at
  all. From 2026-09-14 02:22 to 14:10 UTC the upstream answered every request
  for `comp_ref`, `qpe_1hr`, `qpe_15min` and `precip_rate_radar` with HTTP
  200 and zero steps — 2,018 runs, an 11h 47m total data outage whose
  highest-signal symptom was the least legible line in the UI. Split into
  `B_nonempty` and `B_schema`, each with a summary that says which happened.

- **Parity verdicts never reached the summary.** `_summarize()` was called
  with the sub-check dict *before* the parity verdict was merged in, while
  `_final()` got the merged one. A parity warn therefore set the overall
  status to `warn` while leaving the summary with no `warn=[...]` list, so
  nothing downstream could name the condition — the direct cause of the
  "stale" mislabel above. One dict now feeds both.

### Changed

- **`comp_now`'s freshness threshold widened from -3000s to -2400s.** -3000
  is exactly where a healthy publish cycle ends, so the threshold had no
  slack and a single late cycle failed the check. Measured over 7 days to
  2026-09-15 with the 01:26–15:32 stall excluded (n=9,200): p50 -3227, p90
  -3078, p99 -2750, p99.5 -2122. A cycle publishes at ~-3360 and drifts to
  ~-3000 over about six minutes, so one missed publish lands near -2640 and
  two near -2280; -2400 tolerates one and catches the second. Failing share
  drops from 1.99% to 0.62%, at the cost of ~10 minutes of extra detection
  latency on a genuine stall. The churn mattered: it produced six pass/fail
  flips in the 00:00–01:00 UTC hour on 2026-09-14, an hour before the real
  stall, and the alarms for that stall were bulk-acked at 04:00 and then ran
  unnoticed for eleven more hours.

- `alarm_acks` gains two nullable columns, `severity_at_ack` and
  `status_at_ack`, via the existing idempotent `ALTER TABLE ... ADD COLUMN IF
  NOT EXISTS` pattern. No backfill: `NULL` means "no baseline on record", and
  such an ack is honored rather than revoked on a guess.

- The daily report's JSON now carries `fail_subs`, `warn_subs` and
  `truncated` per subject, so API consumers can reach the same facts the
  sentence states without parsing prose.

## [0.4.10] — 2026-09-14

### Fixed

- **The clip guard was measured in the wrong unit, in the unsafe direction.**
  Gmail's ~102 KB limit applies to the **encoded** body. The HTML ships
  quoted-printable — what `EmailMessage.add_alternative` picks for this
  content — and QP costs **+11%** on this markup, since `·` and `—` are
  multi-byte and every `=` and high byte expands.

  The threshold was `95,000` measured on `len(html)`, which is ~105,450 on the
  wire. There was a live window, roughly 92,000–95,000 HTML bytes, where the
  guard reported the report was fine and Gmail truncated it anyway — precisely
  the failure the fallback was added to prevent, missed because the check and
  the limit were in different units.

  `render_html` now encodes the way the send path does and compares against a
  wire threshold, rather than applying a fudge factor: the inflation depends on
  how much non-ASCII a given report contains, so a constant would be wrong
  somewhere. The log line reports both numbers, and the tests assert on wire
  bytes including that every fixture shape ships under the clip.

  Where the fallback now fires, in wire bytes:

  ```
  4/8 bins mixed:  97,921  -> stacked
  5/8 bins mixed: 106,737  -> compact, ships 67,616
  ```

- **A tooltip trim undid a property from 0.4.6.** Dropping titles from all
  single-status bins also dropped them from grey no-verdict bins — which then
  could not be told apart from a slice where nothing ran, a different
  statement. Titles are kept wherever the color is ambiguous (multi-band bins,
  bins with excluded runs, no-verdict bins) and dropped only where the swatch
  is already its own answer.

### Changed

- **The compact fallback blends rather than steps.** It used a four-step ramp
  on the bin's availability, which could not distinguish a bin that was 40%
  `warn` from one that was 40% `fail` — both landed on the same gold. It now
  mixes the status colors in proportion. Anchors are exact (all-pass is
  precisely `#16a34a`, all-fail `#b91c1c`) and the mix is monotone: more
  failure always moves the swatch toward red.

  Two limits, recorded as properties rather than oversights. A pass/fail blend
  passes through olive near 50/50, which sits close to the warn gold — three
  hues in one swatch cannot be fully unambiguous. And the blend does not floor
  the failing share the way the stacked bars do, so a 1%-fail bin is very
  nearly green. Both are the cost of asking one color to carry a proportion,
  and both are why stacking is the default and this is the fallback.

- Markup trims: band rows drop the duplicate `height` CSS (the attribute
  already says it), and plain single-status bins drop their tooltip. Worth ~4
  KB. Noted honestly: this was expected to move the fallback trigger from 5/8
  to 6/8 mixed bins and did not — 67 KB of the worst case is per-row
  scaffolding that bin trimming does not touch.

## [0.4.9] — 2026-09-14

### Fixed

- **Outlook was showing a different chart from Gmail.** Word has no CSS
  gradients, so the gradient bins collapsed to their `bgcolor` fallback — the
  bin's **worst** status, painted solid. A bin that was 95% healthy read as
  solid red. Defensible while Outlook was the minority; as the primary
  rendering for nearly the whole readership it is the exact "worst of the bin"
  distortion the proportional encoding exists to avoid.

  Bins are now stacked background-colored table **rows**, which Word draws
  natively. One rendering for every client.

  Size was the obstacle: stacked bins cost ~4× the markup and put a 19-row
  report at 119 KB, past Gmail's ~102 KB clip. Two things clear it —
  a single-color bin skips the nested table (117 of 152 bins on a real day are
  one color; that alone took 88.9 KB → 71.0 KB), and `render_html` measures
  itself and re-renders compact above 95 KB so an all-mixed day degrades to
  solid bins rather than losing its tail. That fallback colors by the bin's
  *availability*, not its worst status, so it does not reintroduce the
  distortion.

- **Three alignment faults**, each found behind the last:

  | Fault | Effect |
  |---|---|
  | Bin variants did not share a box — the multi-color cell had no `height` or `border-radius`, the single-color one had both | rows mixing them sat at different sizes and corners |
  | The availability figure had no fixed width, and the strip is right-aligned | `0.0%` pushed the bars ~18px further right than `100.0%`; radars span the full range, so it showed there |
  | `Forecast — Cumulative Precipitation · fcst_total_precip_cum` is 59 chars | wide enough to push the right-hand cell and knock that row out of the column |

  All three bin variants now render one geometry (asserted by reading the
  template), the availability cell is a fixed 54px as both attribute and CSS,
  and products print the name alone — 35 characters at worst.

### Changed

- **Products lead with their name; radars keep their id.** `XSWR` is what
  appears in alarms, check ids and the evidence link, and the call signs are
  the vocabulary the lab speaks. `max_water_level` is not a word anyone says,
  and unlike a call sign carries nothing the name does not. The product id is
  dropped rather than trailed — it still reaches the reader through the
  evidence link, and the plain-text part still carries it where no width can
  break.

- `bar_css` and the gradient path are removed rather than left dormant.

## [0.4.8] — 2026-09-14

### Changed

- **Upstream HTTP timeout raised 35s → 50s.** radarca's latency tail has moved
  again. The 35s comment named the measurement to take — `over_ceiling` on
  `layer0.origin.latency`, "sustained above ~1% means the tail has moved" — and
  it is at **7.2%**. Over 290 uncensored probes in 24 h:

  ```
  p50 4.8s   p75 10.9s   p90 23.0s   p95 41.9s   p99 59.4s   max 120.7s
  ```

  p95 was 5.9–8.4s when 35s was chosen. Buckets above the old ceiling:
  30–40s ×4, 40–50s ×10, 50–60s ×7, 60–70s ×1, 90–100s ×1, 120–130s ×1.

  The same comment warns against raising this for *burst*-induced timeouts, and
  that warning does not apply: `over_ceiling` is **5.6% outside episodes** and
  17.9% during them, so the baseline moved rather than only the peaks.

  **The cadence picks the number, not the latency.** The shortest cadence using
  this client is 60s and read timeouts are not retried, so 50s is one timeout at
  83% of a cycle; 60s would consume the whole cycle. That covers roughly 14 of
  the 24 over-ceiling samples — the 60s, 92s and 120.7s tail is not reachable by
  any timeout this scheduler can afford.

  What it trades away: a 45-second answer is now a slow pass rather than an
  error. That is a real upstream degradation being reclassified, not fixed, and
  `layer0.origin.latency` is the only thing still reporting it — which today
  returns `pass` on samples as slow as 91.9s because its verdict keys off HTTP
  status rather than latency. That check is the natural home for a latency
  threshold; deliberately not in this release.

- **Canary ceiling raised 75s → 150s**, and not optionally.
  `test_latency_canary` asserts the canary's ceiling stays more than 2× the
  operational one, and that assertion failed on this change: measuring a tail
  from inside the ceiling that truncates it is the circularity the canary
  exists to break, and 75s is not far enough above 50s to see past it.

  75s was stale regardless. It was set as "well beyond the worst observed
  (42s)", while this check recorded **120.7s** on 2026-09-13 — a sample that
  reached us only because httpx applies a bare float timeout per-operation
  rather than to the whole request, so the 75s label never was the
  total-request bound it read as. 150s is not a prediction of the true maximum;
  it is a ceiling chosen to be uninteresting, so `timed_out` staying at 0 means
  something.

- `LIVE_TIMEOUT_S` in `validation_tests/test_layer0_website.py` moves with the
  operational ceiling, as its own comment instructs — the live probes hit the
  same endpoint, and a lower ceiling fails for reasons unrelated to the test.

## [0.4.7] — 2026-09-13

### Changed

- **Every subject gets its own row in the daily report, healthy ones
  included.** Perfectly healthy subjects collapsed into a single
  `N nominal: CBAND, …` line to keep the report short. That traded away the
  number a reader most often wants to confirm: `CBAND 100.0% nominal` reads
  differently from CBAND merely being *absent* from the trouble list, and
  absence is ambiguous — it could equally mean the check stopped running.

  Rows are still sorted worst first, so a clean subject costs two lines at the
  bottom rather than attention at the top.

  The evidence link now hangs off healthy rows too, which changes its meaning
  slightly and deliberately: for a row with something wrong the filtered view
  is the evidence for it; for a row at 100% it is the evidence that there was
  nothing. It is also where a clean row's *excluded* runs can be seen, which is
  why `error` and `skip` stay in the link's filter even though v0.4.6 stopped
  counting them — the disclosure line needs somewhere to point.

  Against production the report grows from 51.3 KB to 64.9 KB, 37 KB clear of
  Gmail's ~102 KB clip.

## [0.4.6] — 2026-09-13

### Changed

- **The daily report covers `pass`, `warn` and `fail` only.** `error` means
  Sentinel's own probe failed; `skip` means it declined to judge because a
  dependency was already down. Neither says anything about whether a radar is
  working, and both were moving the figures.

  The effect is larger than it sounds. Measured against the same 24 h window:

  | Subject | Before | After |
  |---|---|---|
  | XSCW | 85.5% | **90.2%** |
  | XSCR | 94.2% | **99.7%** |
  | XSCV | 94.4% | **99.9%** |
  | XSWR | 94.8% | **99.4%** |
  | CBAND | 94.1% | **nominal** |
  | XEBY | 0.0% | 0.0% |
  | *every product* | — | *unchanged* |

  Every radar moved and not one product did, which is the finding in a line:
  the radars' missing percent was our probe erroring against the upstream API
  and being counted as the radar being offline. Errors were class 2 in the
  episode grouping, indistinguishable from a fail — so CBAND's "offline 15m
  across 3 outages" was three API errors, and it now reads nominal, which is
  what it was. The products' losses are genuine fails and stayed put.

  Swatches lose the violet and grey bands with them.

### Fixed

- **`describe()` claimed "no checks in window" for a subject whose every run
  was excluded.** With 1,440 runs in the window that is simply false, and it is
  the plainest possible false claim in a report whose purpose is to be
  checkable. It now reads "nothing conclusive — all 1,440 checks errored or
  were skipped"; a genuinely empty window keeps the old wording. Both are
  pinned, because they are different statements that were sharing a sentence.

### Notes

Dropping two statuses from a report is the easiest possible way to make a blind
spot look healthy — the mistake this codebase has made three times already
(closing alarms on demoted skips, painting skips green, painting errors green
above them). So the exclusion is stated rather than silent:

- The excluded count appears in both renderings, with wording that matches what
  is actually excluded. In the window above: 2,413 of 31,995 runs, 7.5%.
- A slice where every run errored renders in the no-verdict grey, never green,
  and its tooltip says "N not counted" so it differs from a slice where nothing
  ran at all.
- Availability is `None`, not 0%, when nothing was conclusive — calling it 0%
  would invent an outage out of our own blindness.

One honest cost: outage durations grow 5–12 minutes on a ~2 h outage, because
the episode window now runs over the filtered series and failures either side
of an excluded run merge into one episode. The alternative splits one outage
into two on the strength of a run that told us nothing.

`/api/report/daily` renames `inconclusive` to `excluded`, and its meaning
widens from demoted skips to all errors and skips.

## [0.4.5] — 2026-09-12

### Fixed

- **The daily report laid itself out with `display:inline-block`, which Outlook
  does not implement.** Outlook renders through Word; the template used
  inline-block in four places with no `mso` conditionals to compensate, so the
  email came apart there while looking correct in Gmail.

  | Element | What Outlook did |
  |---|---|
  | Swatch strip (`<table display:inline-block>`) | Nested tables are block-level in Word — the strip dropped to its own line, away from the percentage |
  | Availability `%` (`<span>` + `padding-left`) | Padding on an inline element is dropped — no gap |
  | "N nominal" dot (`<span>` + width/height) | Both ignored on a span — the dot was absent |
  | "Open the dashboard" (`<a>` + padding) | Padding on an inline `<a>` is dropped — bare text, no button |

  All four are table cells now, the only horizontal layout primitive Word
  honors: swatches and percentage share one two-cell row, the dot is a one-cell
  table, and the button's padding sits on a `<td bgcolor>` with the `<a>`
  filling it. `display:inline-block` no longer appears in the rendered output.

  The swatches themselves still degrade deliberately: Word has no CSS
  gradients, so it shows the `bgcolor` fallback — a solid swatch in the worst
  status color, which is the grid's own "color = worst status" rule without the
  density. Every other client gets the full composition.

## [0.4.4] — 2026-09-11

Everything in this release is one mistake in five places: **inferring a status
from another one's absence.** A remainder assumed to be `pass`, a manifest
assumed clean because nothing was watching it, an evidence link assumed to show
what the claim was about.

### Fixed

- **Errors rendered as green on the bucketed timeline.** The same assumption
  the v0.3.0 skip fix corrected, surviving one band higher up: that fix added a
  grey band for skips but left the band *above* it hard-coded to the pass
  color, so a cell whose worst status was `fail` drew its fail band, its skip
  band, and then everything left over in green — **including the runs that
  errored**.

  XEBY on 2026-09-11 logged 673 `fail`, 23 `error`, 20 `skip` and **not one
  `pass`** in 24 hours, and every one of its cells drew part green. A radar
  down for weeks showed healthy for the runs where the probe itself failed.

  Cells are now composed from every status: `fail`, `error`, `warn`, `skip`,
  then only what genuinely remains. Two details the tests forced:

  - Sizing bands while walking them let the most severe eat the cell and drop
    the rest — one error among 999 fails vanished, the same "guess low and it
    disappears" failure `MIN_BAD_PX` exists to prevent, moved up a band. Bands
    are collected first and sized second, and when they do not fit, pixels come
    off the **largest** band down to its floor.
  - `pass` is the one band with **no** floor. Giving it one drew a cell that
    was 98.9% failing at 93.75% — rounding a 1.1% healthy share up to a visible
    slice. Defects keep their floors; health has to earn its pixel.

- **The daily report's evidence links appeared to disprove the report.** It
  said `qpe_15min`, `qpe_1hr`, `precip_rate_radar` and `comp_ref` were
  99.5–99.8% over 24 h; "See the checks behind this" showed unbroken green for
  all four. The report was right and the link was wrong, which is the worse way
  round — the reader's correct conclusion is that the numbers are junk.

  These products run every ~60 s, so the window holds ~1,437 runs while
  `/history` renders the newest 500, and `ORDER BY finished_at DESC` puts the
  cut at the *start* of the window. All 19 non-passing runs were in the
  truncated end, and nothing on the page said it had been truncated.

  | Product | Runs | Non-pass | Shown |
  |---|---|---|---|
  | `comp_ref` | 1,436 | 3 | **0** |
  | `precip_rate_radar` | 1,436 | 4 | **0** |
  | `qpe_15min` | 1,438 | 7 | **0** |
  | `qpe_1hr` | 1,437 | 5 | **0** |

  Fixed at all three layers: the link now carries `status=fail,error,warn,skip`
  (only non-nominal rows are ever linked, so every link hangs off a claim about
  something going wrong); `/history` was silently **dropping** the `status`
  deeplink parameter, so the filter would have been ignored even once sent; and
  `/api/history/checks` returns `X-Total-Matching` / `X-Truncated` so the page
  can say "showing the newest 500 of 1,438". That last one matters beyond the
  report — anyone filtering a wide window by hand was getting a truncated
  answer with nothing saying so.

- **Forecast parity warned on 78% of runs for something that was never a
  fault**, and the observed products were not checked for it at all. See
  [0.4.3] for the first half; this release adds
  `classify_timestamp_sequence()`, so a duplicated entry, one image under two
  timestamps, or time running backwards now warns on the observed products
  too. Its policy is deliberately the **opposite** of the forecast one: there,
  repeats are the upstream's normal structure and alarming on them is crying
  wolf; here, none has ever been seen in ~41,000 runs, so one appearing is
  news. The test asserts that asymmetry so nobody harmonizes the two
  classifiers and silently reopens the blind spot.

### Changed

- **The report names its subjects**: `XSWR · Sawyer Ridge`, `fcst_temp ·
  Forecast — Temperature`. Id first — it is what appears in alarms, check ids
  and the evidence link — and the name second, for readers who have not
  memorized five X-band call signs. Names come from `RADAR_META` and
  `check_labels`, the two tables that already hold this vocabulary, so the
  report cannot drift from the dashboard.

- **The report's swatches use the timeline's palette and encoding.** They were
  colored by availability percentage on a separate ramp while the grid colors
  by status composition, so the same hour read two ways. Two colors had drifted
  outright (`#d97706`/`#dc2626` vs `#9a6905`/`#B91C1C`) and `error` had no
  color here at all.

  Each swatch is now the same stack as a timeline cell. Rendering that as
  nested color rows cost ~100 bytes a band and took the email from 46 KB to
  **91 KB** against production — inside 11 KB of Gmail's ~102 KB clip
  threshold, and a clipped report loses its conclusion silently. It is one
  `linear-gradient` per swatch instead, with `bgcolor` carrying the most severe
  color so Outlook (which renders through Word) degrades to a solid
  worst-status swatch — the grid's own rule, minus the density. Back to
  51.7 KB.

## [0.4.3] — 2026-09-11

### Fixed

- **Forecast parity warned on 78% of runs and flapped alarms, for something
  that was never a fault.** `fcst_temp` warned on 265 of 341 runs over seven
  days and opened 25 alarms that all auto-closed, while the condition behind
  them had not changed since at least 2026-09-04.

  The upstream stitches a short-range and a long-range block into one manifest
  and re-lists the long-range block. Captured from production on 2026-09-11,
  `temperature/details_F.json` held **129 entries for 73 distinct files**:

  ```
  pos[  0.. 18]  step  0..18   ts 09-11T19:00 .. 09-12T13:00
  pos[ 19.. 73]  step 18..72   ts 09-12T14:00 .. 09-16T21:00
  pos[ 74..128]  step 18..72   ts 09-12T14:00 .. 09-16T21:00   ← verbatim replay
  ```

  The old rule — every index is the previous plus one — read each replay as
  steps served out of order. Across the week the same manifest appeared at 19,
  74, 129, 187 and 243 entries, one more replay each time, and the mismatch
  count tracked the replay count exactly: 0, 1, 2, 3, 4. It also flapped: the
  short 19-entry form is clean and passes, the long form warned, and the
  upstream alternates between them roughly every half hour.

  `classify_step_sequence()` now judges the sequence as a whole and separates
  two questions the old rule conflated:

  | Condition | Verdict |
  |---|---|
  | A step missing from the range | `warn` |
  | Time not advancing on first occurrence | `warn` |
  | Time out of order inside one block | `warn` |
  | A republished block disagreeing about the times | `warn` |
  | The same forecast time listed twice | reported, `pass` |
  | One file carrying two times where blocks join | reported, `pass` |

  The last row is the judgment call. At the seam a single file carries two
  forecast times — `step18.png` at both 13:00 and 14:00 — so one of those hours
  displays its neighbor's image. That is a real upstream defect, and it does
  not set the verdict, because the index in these filenames is a position
  within its own block rather than a global identity: the same lesson the tilt
  archive taught, where a frame index names a slot and not a frame.

  Being permissive here has an obvious failure mode, and the test found it:
  the first version accepted *any* re-listing, including a block republishing
  the same steps with different timestamps — the upstream giving two different
  answers, which is precisely what must not be swallowed. A republished block
  must now either match what came before or overlap by at most one index at
  the join.

- **Nothing is silenced into invisibility.** The summary carries `rep=` and
  `seam=`, the payload keeps `blocks` / `repeated_entries` / `steps_multi_ts` /
  `defects`, and the timeline drilldown — which rendered parity *only* when the
  verdict was not `pass`, so this would have disappeared from the UI the moment
  it stopped alarming — now states both in plain language regardless of verdict.

- `docs/ARCHITECTURE.md`'s L3B section documented the old rule and still
  claimed the verdict was `fail` on mismatch, which v0.1.2 changed to `warn`.

### Added

- `validation_tests/test_forecast_parity.py`, run against four manifests
  captured from production rather than hand-written ones — the shape that broke
  this is the shape that matters, and an invented fixture is one that agrees
  with its author. Fixtures live in `validation_tests/fixtures/` because
  `samples/` is gitignored, and a test whose inputs are not in the repo passes
  only on the machine that wrote it.

## [0.4.2] — 2026-09-09

### Fixed

- **A restart inside the send hour re-sent the daily report to every
  recipient.** The "already sent today" guard lived in memory, the tick runs
  every five minutes, and the report is now enabled with four real recipients —
  so a deploy at 07:20 would find `hour == 7`, no memory of having sent, and
  mail the professor a second copy. v0.4.0's notes claimed deploys "cannot make
  it drift or double-send"; that was true of drift and of the DST boundary, and
  false of the restart, which is the one that actually happens.

  The guard is now a row in `settings.digest_state`, claimed **before** the
  send and in a single conditional statement:

  ```sql
  INSERT INTO settings (key, value, …) VALUES ('digest_state', …)
  ON CONFLICT (key) DO UPDATE SET value = …
   WHERE settings.value->>'last_sent_date' IS DISTINCT FROM $2
  RETURNING key
  ```

  No row returned means someone already claimed the day. Claiming first means
  the failure mode is a missing report, recoverable from
  `GET /api/report/daily`, rather than a duplicate to a mailing list, which is
  not recoverable at all. A database that cannot record the claim does not
  send. Verified against Postgres, not only against a stub: first claim wins,
  same-day re-claim returns nothing, next day wins.

  A schedule change still releases the claim, so moving the hour forward sends
  today rather than skipping it — and the test for that now uses a fresh task
  per case, because asserting the flag on a task whose previous line had
  already set it passes no matter what the code does.

- **`settings.digest` was stored as a jsonb string, not a jsonb object.** The
  digest's save path passed `json.dumps(cfg)` to a `$2::jsonb` parameter on a
  pool that already installs a jsonb codec, so the value was encoded twice —
  the exact pitfall `admin.py` carries a six-line warning about. It read back
  correctly, which is why it survived review; what it broke was SQL, and it
  broke it silently. `value->>'enabled'` on that row is NULL, so the row cannot
  be inspected or queried like its four neighbours — found while verifying
  something else and getting an empty result instead of an answer.

  New saves write a real object. The loader still unwraps a string, so an
  existing deployment keeps its recipients across the upgrade instead of
  quietly reverting to the disabled defaults.

## [0.4.1] — 2026-09-09

### Fixed

- **The README granted the Apache-2.0 licence and denied it, four lines
  apart.** v0.4.0's rewrite replaced the paragraph under `## License` and left
  the two beneath it, so the section read "Use it, run it, modify it, ship it"
  and then "No license is granted to use, copy, modify, distribute, host, or
  deploy the Software … essentially closed source."

  Worth a patch release rather than a quiet fix on `main`: the README is the
  first thing a reader checks before deciding whether they may run this, and a
  contradiction there resolves to "no" whatever `LICENSE` says. It survived the
  pre-publication audit because the search was for the word "proprietary",
  which the old text never used.

  The disclaimer those paragraphs also carried is kept and now matches
  `NOTICE`: written independently, not a work product of CSU, the CHILL
  facility, its principal investigator's lab or the AQPI program, and not endorsed by
  them. That is a statement of fact, not a licence term.

### Added

- **`SECURITY.md`**, so vulnerability reports arrive privately instead of as
  public issues. It puts the monitored upstream explicitly out of scope —
  Sentinel reads CSU's public endpoints, and demonstrating a Sentinel bug by
  probing them is not in bounds — and draws the line that matters for this
  project: a deployment's own misconfiguration is out of scope, but Sentinel
  making such a mistake easy to commit *silently* is in scope and wanted.
  Rendered into the docs site as **Reference → Security policy**.

- `docs/index.md` states the licence. The docs site is a separate front door
  and never mentioned it.

## [0.4.0] — 2026-09-09

Reporting release, and the release that opens the source.

Sentinel has always been able to answer "is anything wrong right now". It could
not answer "how did the network do yesterday" without someone driving the UI,
which meant nobody asked. The daily report answers it by radar and by product,
unprompted, every morning.

Alongside that, the project is now Apache-2.0 and the repository is public, so
the lab can deploy from GHCR without a token and adapt the code to its own
upstream.

**Upgrading:** nothing breaks and no migration is needed. The report is off
until you enable it at `/admin/digest`, and it needs two things that are easy
to have already: SMTP configured at `/admin/email`, and `SENTINEL_PUBLIC_URL`
set — without the latter the report still sends, but every evidence link is
omitted, which removes the one thing that makes a claim checkable. Send
yourself a test copy from the admin page before adding recipients.

### Added

- **Daily activity report** (`/admin/digest`, off by default). One email each
  morning covering the previous 24 hours, with a row for every radar and every
  product, and a link from each row to the checks behind it.

  Organized by **subject, not by alarm**, which is the whole point. An
  alarm-centric summary of 2026-09-08 would have opened with "nothing needs
  attention" — every open alarm was acknowledged — while XSWR sat at 58.3%
  availability after a continuous 9 h 16 m outage with no open alarm at all.
  For the same reason an acknowledgment never removes a row: an ack means a
  human has seen it, not that it stopped happening.

  Every figure is stated in the terms an operator uses:

  - **Durations, not run counts.** "273 failed checks" says nothing, and
    calling them "missed scans" would be false — a failed check is not a
    missed scan.
  - **Sustained outages and momentary blips counted separately.** Grouping
    consecutive failures naively made XSCV look like it had 19 outages on a
    day it was fine; they were 19 isolated single-run blips totalling zero
    minutes.
  - **No internal vocabulary.** `GHOST_UP` reads as "reported online but sent
    nothing", matching the glosses already in `docs/04-faq.md`.
  - **Availability counts only runs that returned a verdict**, with the share
    excluded disclosed on the report — the same distinction between "we
    checked and it's fine" and "we stopped being able to see" that this
    release series has been correcting elsewhere.

  Config (recipients, hour, timezone, whether to include products) lives in
  `settings.digest` and is editable from the admin UI, so the lab can set it
  up without a redeploy. The daily send fires on a wall-clock hour in the
  configured zone rather than a 24 h interval, so deploys cannot make it drift
  or double-send, and the DST boundary cannot move it.

  A **test copy can be sent to one address** from the admin page — deliberately
  never the configured recipient list, so an operator can see the thing before
  the recipients do. Also renders a live preview without sending.

  `GET /api/report/daily` returns the same computed result as JSON, so the
  email and any other surface can never disagree about a number, and the tests
  assert against data rather than rendered text.

- **HTML email** support in `send_transactional`, as multipart/alternative
  with the text part first. The digest template is single-column table layout
  with inline styles, a dark-mode block, a small-screen block, and bars drawn
  as background-colored table cells rather than images or Unicode blocks —
  images are blocked by default in most clients and block glyphs render
  inconsistently. Kept to ~52 KB because Gmail clips a body over ~102 KB and
  would silently truncate the tail of the report.

### Changed

- **License: proprietary → Apache-2.0, and the repository is public.** The
  previous license granted nothing, which made the deployment docs contradict
  the intent: they explain how to run Sentinel against your own radar network,
  and the license forbade it.

  Apache rather than MIT for the explicit patent grant and the trademark
  reservation — both worth having if an institution adopts the code. `NOTICE`
  carries the attribution and states plainly that Sentinel monitors, and is not
  affiliated with, the AQPI network or Colorado State University.

- **GHCR packages are public,** so `docker compose pull` works with no login.
  `docs/02-deployment.md` previously warned operators *not* to make the
  packages public and documented a PAT with `read:packages` as the required
  path; that advice is now exactly backwards and is rewritten. The token path
  is kept for anyone running a private fork, which is the only case that still
  needs it, and `ops/preflight.sh` no longer reports privacy as intentional.

### Security

- **Redacted an email address left legible in a screenshot.**
  `docs/images/admin-audit.png` had ~26 rows of the audit log blurred and the
  last row missed — a full address, readable, at the bottom edge. Caught in the
  pre-publication audit; a public repository makes every commit permanent, so
  this had to be right before the flip rather than after.

  Also replaced a real person's address used as an input placeholder in the
  digest admin page with `ops@example.edu`.

  The rest of the audit was clean: no credentials in history, no key material
  in the tree (VAPID keys are generated at runtime into the database), no
  private addresses, internal hostnames or NFS paths, and CI using only the
  auto-provided `GITHUB_TOKEN`. The scan was validated against a known control
  string first — a malformed search returns zero hits and looks identical to a
  clean result.

## [0.3.1] — 2026-09-05

### Fixed

- **Historical tilt lookups could not reach the archive they were stored in.**
  `tilt_image.png?time=<ISO>` built an exact-second archive key, but frames are
  captured on radar-display's own ~140 s cadence — so a request could only
  succeed if it named a capture instant precisely. Verified against production
  immediately after the v0.3.0 deploy: a request 40 minutes back returned 404
  while the frames plainly existed (`20:59:56`, `20:57:36`, `20:55:16`, …).

  The storage side of "the archive is deeper than the origin" was working; the
  retrieval side was not, which made the claim true and useless at once.
  Archive-only requests now resolve to the nearest captured frame within 10
  minutes, and return 404 beyond that rather than serving something
  arbitrarily stale as though it were what was asked for. The frame actually
  served is reported in `x-tilt-ts`.

  Confirmed live: 20, 30 and 45 minutes back all resolve from disk with no
  upstream request; two days back still 404s.

## [0.3.0] — 2026-09-05

Archive-completeness release, plus three surfaces that were reporting health
they had not observed.

Sentinel kept only what someone had looked at, so the archive was dense in
Reflectivity and nearly empty everywhere else, and per-elevation tilt imagery
was never stored at all. It now captures every published moment and tilt, and
the tilt archive reaches further back than the origin's own 16-minute window.

The rest of the release is a single recurring mistake in three places: a skip
is not a pass, an unfed sparkline is not a stopped upstream, and an empty
volume is not an empty archive. Each looked like health.

**Upgrading:** `SENTINEL_PREWARM_ENABLED` is off by default and should stay
off unless you have read its cost in `docs/91-env-vars.md`. If you deploy from
`docker-compose.ghcr.yml`, re-read your `SENTINEL_ARCHIVE_HOST_PATH` before
restarting — that file could not previously express it.

### Fixed

- **`docker-compose.ghcr.yml` promised parity with `prod.yml` and did not have
  it.** Its header invites an operator to switch between building locally and
  pulling images by changing the `-f` argument alone. But it hard-coded
  `sentinel_archive:/data/archive` with no host-path indirection, while
  production points that at an NFS share holding 22 GB of imagery — so the
  switch would have attached an empty named volume instead. The stack comes up
  healthy, the gallery is empty, and new captures land on the container disk
  while the real archive sits unreferenced. Nothing errors, because a fresh
  archive and a detached one are indistinguishable. It was also missing
  `/data/cold` and all three retention variables, so the offload that keeps
  the hot database bounded would have silently stopped.

  `validation_tests/test_compose_parity.py` now enforces the claim: matching
  environment keys, matching mount points, and no mount pinned where the other
  file takes a host path.

- **radar-display TLS verification is back on.** The client was created with
  `verify=False` in 2026-05 for an expired certificate. That certificate was
  renewed on 2026-07-14 and is valid to 2026-10-12 — a verified request
  returns 200 — so the workaround outlived its cause by about seven weeks
  without anyone noticing, because nothing was watching for the condition to
  clear. A disabled safety check with no expiry is indistinguishable from a
  permanent one.

  New `layer0.net.radardisplay_tls` verifies the certificate hourly, warns 14
  days before expiry and fails once it lapses, so the next renewal is seen
  coming instead of arriving as every tilt request failing at once.
  `SENTINEL_RD_VERIFY_TLS=0` restores the old behavior if it does lapse —
  an env var rather than a source edit, so the choice stays visible in the
  deployment.

- **The WebSocket `hello` frame reported `0.1.0`,** hard-coded and unrelated
  to `_version.py`. It now reports the real version, which was the third
  independent copy of that string found in two days.

- Two Svelte 5 reactivity warnings: `mapDiv` is now `$state` (a `bind:this`
  target), and `ReportExportModal`'s intentional initial-value capture is
  annotated rather than left looking accidental — an `$effect` re-syncs the
  props on open, which is the only moment new defaults should win.

- **Skips rendered as green on the bucketed timeline.** Two separate paths,
  both asserting we had checked and found nothing wrong when in fact we had
  declined to judge:

  - `cellFill` hard-coded the remainder above a defect band to the pass
    color, so a bucket that was 20% fail and 60% skip drew 20% red over 80%
    green.
  - `pass` outranks `skip` when picking a bucket's worst status, and `pass`
    was in `FLAT_STATUSES`, so any bucket containing even one pass was drawn
    as a single flat green block with its skips erased entirely. This was the
    common case.

  Measured over 24 h at 1 h grain: 141 of 1,093 buckets contained a skip; 59
  rendered as solid green and 2 more as a green remainder. A real example from
  production — `layer0.origin.latency`, 45 runs of which **33 were skipped** —
  drew as `var(--color-ok)`, indistinguishable from a fully healthy hour.

  Cells are now drawn from their composition: the defect band at the bottom,
  then skips in gray, then the share that really passed. The server sends
  `n_skip` alongside the existing per-status counts to make that possible.

  This is the same mistake the alarm engine was making by closing alarms on
  demoted skips, and it matters more here — the grid is what an operator scans
  to decide whether to look closer at all, so a blind spot that looks healthy
  is the one thing it must never draw.

  Ambiguity resolves the opposite way from `badFraction`: a server too old to
  send `n_skip` grays nothing, because gray means "no data" and inventing it
  would be its own lie. The exception is a `skip`-status cell, which can only
  mean every run skipped. Skips also yield to the bad band rather than the
  reverse, so one failure among 999 skips still draws its `MIN_BAD_PX` floor.

- **Sparklines drained away while an operator watched a healthy system.** They
  were seeded once at page load and thereafter fed only by WebSocket `run`
  events — which the backend broadcasts **only when a check's status
  changes**. On a healthy system that is almost never. Measured on production:

  | | |
  |---|---|
  | Runs in 2 h | 2,698 |
  | Of those, status changes (i.e. broadcast) | 104 — **3.85%** |
  | Live WS capture, 120 s | 2 `run` events, **4 metric samples** total |

  With ~18 sparklines on the page, most received nothing at all. Meanwhile
  `Sparkline` advances its own `now` every 5 s, so the window kept sliding
  while no samples arrived: the trace drained from the right and eventually
  emptied.

  That is worse than a blank decoration. An emptying right edge is exactly
  the shape the component uses to mean *"this upstream has stopped"* — the
  signal it was rewritten to show after the 2026-05-19 outage, where a frozen
  trace fooled the operator. The bug made healthy checks wear the appearance
  of dead ones, and it looked most convincing precisely when someone sat and
  watched, which is when they were most likely to believe it.

  Fixed by polling, not by broadcasting more: streaming every run is what
  wedged the browser tab at ~30 events/minute, which is why the
  transition-only filter exists. New `GET /api/checks/-/metrics_recent`
  returns many series in one request, with `since` so a steady-state poll
  carries a handful of points rather than the whole window, and the dashboard
  refreshes sparklines on the existing status tick and on tab re-focus.
  Samples already delivered by the WebSocket are de-duplicated by timestamp.

### Added

- **Tilt imagery is now cached and archived like everything else.** The
  per-elevation PPI stack from radar-display went straight upstream on every
  request with `cache-control: no-store` and none of the protections the
  radarca image paths have had since 2026-08-27 — no LRU, no single-flight, no
  negative cache, no concurrency cap and no archive. Scrubbing a tilt loop is
  exactly the workload those were built for. `tilt_image.png` now resolves
  through the same `_serve_source` ladder (LRU → archive → upstream) and
  reports its provenance in `x-sentinel-cache`.

  Two things about tilts made this more than a wiring change:

  - **radar-display stamps frames in Mountain time.** `Time.Value` is a naive
    string with no offset and no zone — and it is neither UTC nor the radars'
    own Pacific: the radars are in California, but radar-display is hosted at
    CSU. Verified live, frame 0 read `13:56:55` while UTC was `19:58:02`. A
    naive parse files every frame 6–7 hours out, with the error moving twice a
    year with DST.
  - **Frame indices are positions, not identities.** `..._0.png` means
    "newest" and the window shifts every ~140 s, so the same URL names a
    different image minute to minute. Archive keys are derived from capture
    time instead, which is also what makes history queryable.

  Because every served frame is archived, `tilt_image.png?time=<ISO>` reaches
  back past radar-display's own 7-frame (~16 min) window — **the archive is
  now deeper than the origin.** Frames outside the live window are served from
  the archive or 404; they are never re-requested upstream, because no URL
  still names them.

- **`SENTINEL_PREWARM_ENABLED` — continuous capture of every moment and
  tilt.** The archive was demand-driven, so it was dense in Reflectivity and
  empty elsewhere: in the 7 days to 2026-09-05 it gained 19,540 Reflectivity
  frames against 36 Velocity, 35 ZDR, 35 PhiDP and 1 RhoHV. The moments an
  operator would most want to compare against reflectivity were precisely the
  ones not kept, and the first look at any of them was also the slowest.

  A sweep walks 25 moment streams (X-band ×4, CBAND ×5) and 60 tilt streams
  (5 radars × 4 elevations × 3 moments), skipping combinations that do not
  exist upstream — X-band publishes no RhoHV, and requesting it anyway would
  404 five streams on every sweep forever.

  **It ships off.** It is the only thing in Sentinel that generates upstream
  traffic nobody asked for, and the increase is not marginal: ~4,000 →
  ~49,000 images/day, ~280 MB → ~1.1 GB/day, against two systems belonging to
  other people. It reuses the same LRU, archive and single-flight as operator
  traffic, so steady-state cost is one fetch per genuinely new frame rather
  than one per sweep. `prewarm.fetched` vs `prewarm.already_had` in
  `/api/_debug/stats` shows whether that is holding.

### Fixed

- **`/api/version` reported `0.2.0` on v0.2.1 and v0.2.2.** Nothing in CI
  compares `backend/_version.py` to the tag, and the release process never
  mentioned bumping it — the step lived only in `_version.py`'s own docstring,
  which pointed at the release doc, which pointed back. Both releases shipped
  a build that misreported itself. The step is now step 0 of the documented
  process, with the reason it is easy to miss.

## [0.2.2] — 2026-09-05

Backup-integrity release. v0.2.0 hardened `ops/backup.sh` and, in the same
commit, changed the defaults it ran with — so the new guard began refusing to
write to a destination that commit had just repointed at local disk. Nightly
backups aborted for two days on the reference deployment and nothing said so,
because the check built to announce exactly that was never wired up.

**Upgrade if you take backups.** The mount-guard defaults changed, and the
freshness check now needs a directory mounted at `/data/backups` to work at
all. Existing dumps are unaffected — nothing in this release touches, moves or
prunes them differently.

### Fixed

- **Nightly backups had been aborting since 2026-09-03.** Hardening the backup
  script in v0.2.0 moved `SENTINEL_BACKUP_DIR`'s default from the NFS share to
  `/var/backups/sentinel`, and `SENTINEL_BACKUP_MOUNT_ROOT`'s default from the
  share to `$DEST`. The cron line carried no environment and relied entirely on
  those defaults, so from the moment the change deployed the mount guard
  correctly refused to write to a non-mount — a path the same commit had just
  repointed at local disk. The guard worked exactly as designed; the defaults
  it was paired with did not. Two nights of backups were lost.

  Three things were wrong, and each would have caused this alone:

  - **`MOUNT_ROOT` defaulted to `$DEST`.** A share is mounted at a root and
    dumps live in a subdirectory beneath it, so the directory you name is
    almost never a mountpoint itself. It now resolves the filesystem `$DEST`
    actually lands on, and rejects the root filesystem explicitly — `/` is a
    mountpoint, so testing for one is not enough to catch a detached share.
  - **The guard was armed by default while the default destination was local
    disk.** Those two defaults contradict each other: a fresh install would
    abort every night with nothing misconfigured. Naming a directory now means
    "verify my storage is attached"; taking the default means "local disk is
    fine".
  - **`--check` wrote `status.json`.** It exits through the same `EXIT` trap
    that records outcomes, so the documented config-validation command wrote
    `status=ok` with a fresh timestamp and an empty artifact — and
    `layer0.self.backup`, which keys on status and age, reported *"last backup
    0.0h ago"*. Running `--check` reset the staleness clock, so an operator
    validating their config while real backups failed would have been told
    everything was fine indefinitely. `status.json` now records backup
    attempts only.

- **`layer0.self.backup` was watching nothing.** The check exists to make
  exactly this failure loud, and reported `skip — backup monitoring not
  configured` throughout, because no compose file mounted the backup directory
  at `/data/backups`. Both deploy stacks now bind it read-only via
  `SENTINEL_BACKUP_HOST_PATH` / `SENTINEL_BACKUP_PATH`, and the shipped example
  env files say to set it to the same path as the cron job.

  The `.env.deploy.example` cron recipe was also self-defeating under the new
  rule — it named `/var/backups/sentinel` explicitly, which arms the guard on a
  root-filesystem path. Rewritten to show the local-disk and network-share
  forms separately.

- **`ops/backup.sh` now has tests.** `validation_tests/test_backup_guard.sh`
  covers the guard matrix and the status-file discipline, and is verified to
  fail against each of the three regressions above.

## [0.2.1] — 2026-09-05

Alert-fidelity release. Three bugs that all pointed the same way: Sentinel
was reporting recoveries that had not happened, and re-announcing outages it
had already told you about. The lab team flagged alert frequency as their
main concern before deploying, and this is the answer to it.

Nothing here changes what Sentinel *detects* — every check, threshold and
timeline cell is untouched. It changes what counts as news.

### Fixed

- **Un-acking an alarm did not restore push paging.** `is_acked()` filters
  `revoked_at IS NULL`, but the deferred-push liveness re-check did a bare
  `EXISTS` on `alarm_acks`. An ack revoked during the delay window still read
  as acked, so the operator asked to be paged again and nothing arrived. The
  two paths now agree.

  Ack semantics are otherwise confirmed correct and are now covered by tests:
  `alarm_acks` is keyed on `alarm_id` with no user scoping, so an ack by
  anyone silences that alarm for everyone; and `engine._process` checks
  `is_acked` *before* resolving a route, so an acked alarm dispatches nothing
  through email, console or webhook — including `repeat_interval` re-sends,
  regardless of severity.

  Worth knowing, because it is not obvious: an ack binds to the alarm ROW,
  not to the check/target. Anything that closes and re-opens an alarm
  discards it. Production had acked `layer2.radar.XEBY` twice (alarms 27484
  and 27386); both were closed by a demoted skip, and all five subsequent
  re-opens arrived unacked and paged again. That is fixed upstream by the
  demoted-skip change above — with the alarm staying a single row, the ack
  now sticks.

- **A route keyed on `status_at_open` matched at open time and silently
  matched nothing at dispatch time.** `status_at_open` is written into the
  `alarms.payload` JSONB, but `_matches` does a flat `alarm.get(k)`. The two
  call sites disagreed about shape: `evaluate()` builds a flat dict to resolve
  the hold-down (matched correctly), while `_process()` passes the alarms row
  straight through (never matched). `_process` reads `route is None` as "no
  route configured" and returns, so the failure had no error, no warning and
  no log line — the only symptom was an empty `notification_log`.

  Production is configured with exactly one route, `{status_at_open: error}`.
  537 matching alarms opened in the 7 days to 2026-09-05 and **zero**
  notifications were dispatched; the newest row in `notification_log` predates
  the config change by months. `compute_severity` reads the same field, so
  duration-promotion to `critical` was dead for the same reason.

  Row and payload are now merged into the match shape once, in
  `flatten_alarm`. Real columns win over payload keys of the same name, so a
  stale payload can never steer a route keyed on `stage` or `severity`.

  **Operators upgrading past this fix should re-read their routes before
  restarting.** Any route keyed on `status_at_open` has been inert and starts
  firing — including its `repeat_interval`, which for a long-running outage
  means one notification per interval for as long as the alarm stays open.

- **A target that never recovers was re-alerting every few hours.** The
  scheduler demotes `fail`/`error` to `skip` when a dependency is unhealthy,
  so one upstream fault doesn't paint 37 downstream cells red. Three places
  then read that row as *good news*: `evaluate()` closed the alarm,
  `non_pass_streak_start()` reset the hold-down clock, and the stale-ACK sweep
  counted it as a clean run. A demoted skip is a decision **not to judge**,
  not an observation of recovery.

  The result was a cycle that looked exactly like flapping on things that were
  not flapping at all: alarm opens → upstream blips → alarm *closes*
  ("resolved!") → blip ends → hold-down re-arms from zero → a brand-new alarm
  opens and escalation restarts at step 1. Because Web Push fires on
  `alarm_open`, every lap through that loop was another notification.

  Measured over the 7 days to 2026-09-05, on targets that never came back:

  | check | alarms opened | closes caused by a demoted skip |
  |---|---|---|
  | `layer2.radar.XEBY` | 18 | 17 of 17 |
  | `layer1.product.water_depth` | 3 | 2 of 2 |
  | `layer1.product.max_water_depth` | 3 | 2 of 2 |
  | `layer1.product.water_level` | 3 | 1 of 1 |

  Not one of those closes was an actual `pass`. XEBY had been continuously
  non-pass since **2026-07-18** — seven weeks — while the hold-down query
  believed its problem had started 21 hours ago, because a dependency blip had
  reset the clock. Fleet-wide there were 3,274 demoted skips in the window.

  The ratio is the tell: a check that genuinely recovers sometimes has a low
  false-close rate (`XSCW` 6 of 93), while a permanently-down target has
  **100%** of its closes falsified. So the noise landed exactly where it was
  least informative and least welcome — on the things the operator already
  knew were broken.

  Recovery latency is unchanged. A `pass` still closes instantly, and so does
  an *intrinsic* skip — a check that ran and legitimately had nothing to
  assess. Only the three demote reasons (`upstream_unhealthy`,
  `local_dns_error`, `local_network_offline`) are now inconclusive, and they
  are declared once in `alarms.suppression` with a test asserting the
  scheduler still emits exactly those strings.


## [0.2.0] — 2026-09-03

Deployability release. v0.1.x was a system its author could run; this is
the first version another team can stand up, keep running, and trust the
alerts from. Every change below came from operating it or from auditing it
against an outside operator who has none of the context.

### Added

- **Upstream slow-episode correlation (`layer0.origin.episode`).** radarca does
  not fail to respond — 112 live probes of `/api/radar-status/` all returned
  HTTP 200. It answers slowly: steady-state p90 8–13s and rising, with episodes
  roughly half-hourly pushing the tail to 26–42s. Requests still waiting when
  an episode lands raise `ReadTimeout`, and they arrive in bursts: 153 of 268
  read timeouts over 7 days fell inside 20 minutes where 4+ checks timed out
  together, one burst covering 15 checks in a single minute. The new check is
  the single point of blame for those, so the operator gets one page naming the
  scope instead of fifteen. Nothing is hidden — every check keeps its own
  verdict and timeline cell; only the alarm collapses, via
  `alarm_only_depends_on`. `layer0.net.*` and `layer0.self.*` are exempt, so our
  own network and disk faults can never be excused by upstream.
- **`read_timeouts` counter** on `HttpClient`, exposed in `/api/_debug/stats`.
  Watch it against `total_requests`: a sustained rise means upstream's latency
  tail has moved and `DEFAULT_TIMEOUT_S` wants revisiting.

- **`docs/04-faq.md` — FAQ for the lab team.** Ten questions for people who
  use Sentinel's readings rather than its code: what it watches (public
  radarca APIs only — no privileged access), `fail` vs `error`, why per-radar
  thresholds differ, why five simultaneous red radars is one incident, whether
  history can change, and an explicit "what Sentinel does not do".



- **Upstream API errors were inflating the outage picture.** Investigation on
  2026-08-25 found 14.2% of check runs in a fail/error state, and traced it to
  three separate mechanisms rather than actual radar downtime.

  **Upstream latency changed regime on 2026-08-16.** Our own `latency_ms` p95
  went from ~2.4 s to 5.9–8.4 s and stayed there; a 25-probe live sample of
  `/api/radar-status/` measured p50 3.4 s, **p90 17.5 s**, max >25 s. The HTTP
  client's 12 s timeout — tuned when p95 was 2.4 s — sat *below* upstream's
  p90, so successful-but-slow responses became error ticks: 2–31/day before
  Aug 16, then 1,500–1,800/day. Timeout raised to 20 s, and idempotent GETs now
  retry once with jittered backoff on transport errors and 429/5xx (28% of all
  errors were isolated single ticks that the next run already recovered from).
  4xx other than 429 are not retried.

  **Six checks were fetching the same URL.** Each of the six radar checks
  independently `GET`s `/api/radar-status/` every cycle — 4,320 calls/day where
  720 suffice — so one slow response produced six simultaneous "radar
  unreachable" errors. Now a single short-TTL, single-flight memo shared across
  the fleet. Also, `_declared()` returned `None` both when the API failed *and*
  when it answered fine but omitted a radar, labeling both "radar-status API
  unreachable"; those are now distinct messages.

  **`error` was rendered as `fail`.** Both ranked equally in the history
  aggregation and shared `--color-fail`, and the header strips summed
  `fail + error` into a single "F". "We could not measure it" is not "it is
  broken." `error` now has its own rank (below `fail`), its own token
  (`--color-error`), and its own counter.

- **Disk-full outage: `latest_per_check()` no longer sorts the whole table.**
  Production stopped collecting from 2026-08-01 23:56 UTC to 2026-08-08
  17:44 UTC — 6 d 17 h — because the local disk filled. Root cause was a
  query/index mismatch: `Store.latest_per_check()` orders by `finished_at`,
  but the only index on `check_runs` was `idx_run_check (check_id,
  started_at DESC)`. With no usable index the planner chose Seq Scan + full
  Sort, and with `work_mem=4MB` / `temp_file_limit=-1` each call spilled
  ~1.4 GB into `base/pgsql_tmp`. The method is called from the scheduler
  tick, every alarm evaluation, and every `/api/status` poll; at 2.2 M rows
  the calls took ~2 min each, arrived faster than they drained, and stacked
  15 deep — 13 GB of temp files, disk full, Postgres wedged. At 25 k rows in
  May the same query sorted in memory in milliseconds, which is why it
  shipped unnoticed.

  Three independent defences now:
  - `idx_run_check_finished (check_id, finished_at DESC)` — the missing index.
  - The query is now a recursive loose index scan over the ~40 distinct
    `check_id`s instead of `DISTINCT ON`. Postgres has no skip scan, so
    `DISTINCT ON` reads every row and heap-fetches every tuple even with a
    perfect index — measured 6.8 s / 1.9 M buffer reads. The rewrite is
    **3.2 ms / 160 buffer hits**, and stays flat as `check_runs` grows.
  - `temp_file_limit=1GB` + `log_temp_files=64MB` on the Postgres service, so
    a future regression fails one query loudly instead of taking the host
    down.

- **Archive I/O no longer blocks the event loop.** `save_image()` and
  `lookup_by_source()` did synchronous `write_bytes`/`read_bytes`/`exists()`
  inline in async functions. Harmless on local disk; with the archive now on
  a `hard` NFS mount, a single NAS reboot would have blocked the entire
  backend — every check, the API, and the WebSocket fan-out — not just
  archiving. Both paths now go through `asyncio.to_thread`.

- **Unbounded container logs.** No `logging:` block existed in
  `docker-compose.prod.yml`, so the json-file driver grew one file forever;
  the backend's had reached 1.6 GB. All three services now rotate at
  50 MB × 3.

- **`layer2.xband.fleet` — fleet correlation check.** Over 14 days, **80.2%**
  of `GHOST_UP` runs occurred while 4–5 X-band radars were ghosting
  simultaneously; only **2.8%** were isolated. The largest episode had XSWR,
  XSCR, XSCV and XSCW entering `GHOST_UP` at `2026-08-13 12:29:52` and leaving
  at `2026-08-16 19:29:54` — sub-second alignment across four sites, 79.0 hours
  apart. Radars at separate sites do not fail in lockstep; that is one upstream
  event being counted as four multi-day radar outages.

  The check fails when ≥4 of 5 X-band radars are unhealthy at once, and the
  per-radar X-band checks now list it in `depends_on` so the existing
  dependency-suppression machinery records their alarms but suppresses the
  duplicate notifications. An isolated radar failure is unaffected and still
  pages. `layer2.radar.CBAND` deliberately does not depend on it — different
  band and site, and it stayed healthy (2,301 passes) right through the
  episodes above, which is what proved the API itself was fine.

  Note this makes the verdicts *more* accurate, not quieter for its own sake:
  the 79-hour episode was a real data outage. It was simply one of them.

- **`validation_tests/test_api_error_handling.py`** — 21 assertions over retry
  semantics, fetch sharing, and fleet correlation. The load-bearing cases are
  the negative ones: a retry that still fails must not count as a save, an
  isolated radar failure must still page, and CBAND must never be suppressed by
  an X-band event.

- **Retention / cold-storage offload** (`backend/retention.py`). A daily
  sweep at `SENTINEL_RETENTION_HOUR_UTC` (default 09:00) exports
  `check_runs` + `metric_samples` rows older than
  `SENTINEL_DB_RETENTION_DAYS` to gzipped CSV under `SENTINEL_COLD_ROOT`,
  then drops them. **Offload, not delete**: the export is fsync'd and its
  COPY row count verified against the count about to be removed, and any
  mismatch aborts before the delete. Sweeps are bounded by a snapshot taken
  before the export, so rows written mid-sweep are never in its delete
  predicate. Production: 60 days. Guarded by
  `validation_tests/test_retention_offload.py`.

- **`SENTINEL_ARCHIVE_RETENTION_DAYS` now does something.** It has been
  parsed into `Settings.archive_retention_days` since the archive feature
  shipped and read by *nothing* — a documented knob that silently did
  nothing. It now drives `retention.prune_archive()`, keyed on `last_seen_at`
  so recurring content stays live. Production leaves it unset (permanent);
  the archive lives on 2.5 TB of NFS and there is nothing to gain by pruning.

- **`layer0.self.disk`** — Sentinel monitors its own host. Reports local-disk
  and archive-mount headroom every 5 min, warning at 75% and failing at 88%
  (`disk_warn_pct` / `disk_fail_pct` in the global thresholds). A hung NFS
  mount is reported as a warn via a 10 s statfs timeout rather than hanging
  the check. This check exists because in August 2026 every radar check was
  green while the box hosting them ran out of disk.

- **`ops/backup.sh`** — nightly `pg_dump | gzip` to the NFS share, keeping
  the newest 14, with a gzip integrity check and `.part`-then-rename so a
  truncated dump is never mistaken for a good one. Runs at 08:00 UTC, an
  hour ahead of the retention sweep, so every night's backup predates the
  offload that removes rows.

- **Data mounts are now configurable**, via `SENTINEL_ARCHIVE_HOST_PATH` /
  `SENTINEL_COLD_HOST_PATH`. Both accept a bare docker volume name (dev
  default) or an absolute host path (bind mount). Production points them at
  `/mnt/aqpi-data/{archive,cold}` on the Erebor NFS share so the container
  disk stays light. `pgdata` deliberately stays on local disk — Postgres
  needs fsync/locking semantics NFS doesn't reliably provide.

- **`docs/MAINTENANCE.md` "Disk space"** — storage layout, the full
  post-mortem above, retention/offload configuration, how to restore
  offloaded rows, backups, and what to do when `pgsql_tmp` starts growing.

- **Map: per-radar tilt selection.** When exactly one X-band radar is
  active, a "Tilt" dropdown appears in the Layers panel listing that
  radar's scan elevations (e.g. XSWR: 2.5/3.5/4.5/5.5°). Picking an
  elevation overlays the corresponding PPI from the CSU Web Radar Display
  (radardisplay.engr.colostate.edu), replacing radarca's single
  pre-rendered sweep for that radar. radar-display only carries Z / V /
  ρhv, so Zdr + ΦDP tabs disable while a tilt is engaged. The time strip
  rebinds to radar-display's 7-frame loop (~14-min window, ~2-min
  cadence) so play + scrub animate the chosen tilt; engaging a tilt
  turns the composite off since the two run on different timebases. New
  backend proxies `/api/upstream/tilt_steps` (all 7 frame timestamps,
  parallel-fetched) + `/api/upstream/tilt_image.png`, behind a dedicated
  verify=False client (radar-display's TLS cert is expired). CBAND +
  NEXRAD aren't in that directory, so the control never appears for them.

- **Map: Stream gauges (NWM USGS sites).** Fourth toggle in the
  Geography section. Renders the 468 USGS sites parsed from radarca's
  `stream_data.csv`, with two tiers: R-status (52 real-time sites,
  larger filled blue circles) and B-status (416 basic sites, smaller
  faint dots). Click a marker → MapLibre popup with the COMID; for
  R-status sites it fires the per-COMID forecast + observed fetches
  and patches the popup body in once the values land. New backend
  endpoints `/api/upstream/stream_gauges` (parsed CSV, 1h
  server-side cache) and `/api/upstream/stream_data` (proxy for the
  per-COMID time-series).
- **Map: Geographic reference layers.** Two new toggles in the Live
  map's Layers panel under a new "Geography" section, both persisted
  per browser:
  - **Watersheds** — HUC-8 subbasin outlines for NorCal, sourced from
    the USGS Watershed Boundary Dataset, simplified to ~1 MB and
    served as a static GeoJSON asset.
  - **Reservoirs** — fifteen flood-relevant NorCal dams (Shasta,
    Oroville, Folsom, New Bullards Bar, Don Pedro, Berryessa,
    the secondary archive, New Melones, Camanche, New Hogan, Englebright, Indian
    Valley, Whiskeytown, Black Butte, San Luis) rendered as labeled
    point markers.
- **Map: Terrain hillshade toggle.** Third Geography toggle —
  hillshade from AWS Open Data terrarium-format DEM tiles. Inserted
  below the dynamic raster overlays so CoSMoS water-depth composites
  render on top of terrain shading, giving an inundation-vs-topography
  view. Free tiles; no API key.
- **Map: CoSMoS composites.** The Composite picker grows a new
  "CoSMoS (Bay)" group with Water Depth · Water Level · Max Water
  Depth · Max Water Level. The picker's per-composite extent table
  already supported the Bay-only extent; just had to surface the four
  hydro products there.

### Changed

- **Read timeouts are no longer retried.** A `ReadTimeout` means upstream took
  the connection and went quiet — alive but saturated. We have already cost it
  a full timeout, and the retry lands while it is still struggling; measured
  counters said it rescued about 1 in 9 while doubling our wall cost per cycle
  (20s → 40.5s on a 120s cadence). `ConnectTimeout`, `ConnectError` and 5xx
  stay retryable — those cost upstream nothing.
- **The check fleet is de-correlated.** Checks looped on a fixed period, so any
  set starting together stayed in lockstep forever: 10–15 checks landing in the
  same second was routine and 33–34 happened. Added ±5%-of-cadence zero-mean
  per-cycle jitter (floor 2s), and widened the initial topological stagger from
  2s to 8s per rank with the within-rank spread filling the whole step. Ranks
  still start strictly in order. Measured in production, excluding the boot
  transient: seconds carrying 8 or more concurrent checks fell from **17.0% to
  1.3%**, and the mean from 3.44 to 1.50 checks/second. The *worst* single
  second is unchanged (13 → 14) and that is expected — jitter makes phases
  drift, so occasional coincidences still happen; what it removes is the
  *sustained* lockstep, which is what was converting upstream's slow episodes
  into our timeouts.


- **Sparkline: hybrid value + flow representation.** The pure
  count-per-bucket rewrite from 2026-05-19 fixed the outage-spoofing
  failure mode but homogenized every check's trace under normal
  operation (all sparklines became the same low-amplitude wave). The
  bucket loop now plots per-bucket mean of `value` for non-empty
  buckets, with empty buckets still dropping to baseline. Per-check
  signal returns; outage-detection behavior preserved.

### Fixed

- **An image-fetch read timeout was reported as a broken product.** The image
  fetch set `F_image_exists=fail` on *any* exception, rolling the product up to
  `fail` — a red cell asserting the image is missing when all we knew was that
  upstream did not answer in time. The manifest fetch on the same check already
  returned `error` for the identical cause, so the verdict depended only on
  which of the two fetches the slowness happened to land on. Now returns
  `error` + `reason=upstream_api`. Applied retroactively to 121 rows spanning
  2026-06-18 → 2026-08-31; the as-observed verdict is preserved under
  `payload.original`, and re-running the job changes nothing.
- **The episode detector undercounted**, seeing 10 of 14 concurrent timeouts,
  because product checks handle their own image-fetch errors and never reached
  the scheduler's handler. Both product fetch paths now feed it.
- **`payload.image_error` recorded an empty string** — `str()` on an httpx
  `ReadTimeout` is `""`. The exception class is captured alongside it.

- **GHOST_UP thresholds were measuring the wrong quantity.** The check gates
  on `now - newest_published_timestamp`, which includes upstream's
  **publication lag** (~300–500 s on this fleet), but `RADAR_SILENT_FAIL_S`
  was calibrated from *inter-scan cadence* (~120 s). Several thresholds were
  therefore impossible to satisfy: XSWR scans every 120 s and delivers ~27
  images per poll — a healthy radar — yet reported `GHOST_UP` on **96%** of
  runs in the 24 h to 2026-08-26, because its 240 s threshold sat below the
  publication lag alone.

  Recalibrated from 1.5× the observed p99 of `primary_age_s` over 24 h of
  healthy operation: XSCV 600→660, XSCW 720 (kept), XSCR 300→**780**,
  XSWR 240→**660**, CBAND 600→**1080**, XEBY 300 (kept).

  **This cannot hide an outage.** A radar publishing no images is not-fresh
  regardless of threshold (`primary_n == 0`), and 5,042 of XSWR's 7,950
  GHOST_UPs over 14 days were exactly that. Thresholds govern only the
  "images present but stale" case, where the cost is detection latency — a
  frozen XSWR feed is now caught in 11 minutes instead of 4.

  Applied retroactively: 231,430 rows evaluated, **6,406 reclassified**
  (all `GHOST_UP` → `HEALTHY`; XSWR 2,900, XSCR 2,401, CBAND 1,056, XSCW 43,
  XSCV 5, XEBY 1). Verified after: zero-image ghosts 37,872 before and after,
  no rows deleted, all originals preserved, and the 79-hour 2026-08-13 fleet
  episode still recorded in full across all five radars.

- **`tune_silent_fail` perpetuated the same error.** It recommended from max
  inter-scan gap while computing — and printing — the newest-image age it then
  ignored. Worse, it recommended 480 s for CBAND, *below* CBAND's observed age
  p99 of 717 s, which would have started false-firing a healthy radar. Now
  recommends from `max(gap, age)` and flags `[lag-dominated]` radars.

- **L2 reprocessing was a silent no-op.** `_reverdict_l2` read
  `payload["reconcile"]`, a key `layer2_radar` has never emitted, so every row
  returned `None` — which is where the belief that "historical L2 can't be
  reprocessed" came from. Verified: 0 of 231,356 rows carry `reconcile`,
  212,572 carry `observed`. Rewritten against the real shape, preserving the
  original verdict/status/threshold under `payload.original` (first one wins
  across repeated runs) and refusing outright to touch a zero-image row.

- **L2 payload recorded the wrong threshold.** It stored `self.silent_fail_s`
  (the constructor default) rather than the live threshold the run was gated
  on — the field read 240 while `silent_fail_band` read `[594, 726]`. That
  disagreement would have fed a wrong "original" threshold into the reprocess
  audit trail.

## [0.1.2] — 2026-05-19

**Severity model reshape.** The status→severity mapping was lossy:
warn-status (degraded), fail-status (broken), and error-status (check
crashed) all opened at severity=warn, making `severity_floor` unable
to distinguish "degraded" from "broken." Reshaped so the three
routing tiers map onto operational priority.

### Changed

- **Status → severity mapping**:
  - `warn` → `info` (was `warn`) — "attention required, degraded but not broken"
  - `fail` → `warn` → `critical` after 30 min — "action required, broken"
  - `error` → `warn` → `critical` after 30 min (was warn with no promote) — same tier as fail; check itself crashed is also a broken state
- **`severity_floor` semantics** now align with operational tiers:
  - `info` = notify on everything
  - `warn` = notify on broken only (fail / error)
  - `critical` = notify only on long-running outages (broken > 30 min)
- **Per-check verdict adjustments** (`docs/93-severity-audit.md`):
  - `layer0.website.root_notfound`: fail → warn. Marker miss means upstream restructured the not-found page; service still works.
  - L1 product `parity` sub-check: fail → warn. Upstream HRRR pipeline glitches are data-quality issues, not outages.
- **Push routing editor copy** in both surfaces now reads with the new vocabulary: "All / Broken only / Long outages" rather than "info+ / warn+ / critical only."
- **`/admin/alerts` cheat-sheet** rewritten to surface the three tiers (Action / Attention / Informational) directly.

### Added

- **`docs/93-severity-audit.md`** — full per-check classification
  table. Source of truth for "what tier does this check land in
  when it trips."
- **"My devices" link** in the admin sidebar (mirrors the auth-chip
  link). Users were looking in admin first; the redundancy wins.
- **Click-friendly match-pattern picker** on `/settings/devices`.
  Ports the mobile editor's chip grid: pre-populated radar +
  product chips, click to toggle. Products grouped by category
  (Radar Data / Atmospheric Forecast / CoSMoS / NWM) to match the
  home page.
- **Custom pattern fallback** retained as a collapsible
  `+ add custom pattern` details block in the chip picker.

### Notes for operators

Existing alarm rows keep their `severity` value — the reshape
applies to **newly-opened** alarms only. Existing routing rules
that filter on `status` continue to work unchanged.

If you previously set `severity_floor: warn` expecting "all alarms"
(because pre-v0.1.2 everything opened at warn), you now have
"broken only" behavior. Switch to `severity_floor: info` for the
old all-alarms behavior, or keep the new default if you only want
to be paged on broken states.

## [0.1.1] — 2026-05-19

Patch release. Comprehensive documentation site, smart-delay push
notifications, and a handful of UX polish fixes that fell out of
real operation against the live deploy.

### Added

- **MkDocs Material documentation site** at
  `https://jkmesches.github.io/SentinelProject/`. Thirteen docs
  organized into Operate (getting-started, deployment,
  administration, maintenance, troubleshooting, porting), Develop
  (architecture, extending-checks, extending-api, extending-ui,
  alarm-engine), and Reference (env-vars, glossary,
  release-process, changelog). Builds + deploys on every push to
  `main` via `.github/workflows/docs-publish.yml`.
- **Screenshot capture script** (`scripts/capture_admin_screenshots.py`)
  using Playwright. Logs in via the standard auth flow + snapshots
  every admin page on desktop + the mobile shell. Re-runnable
  whenever the UI shifts.
- **Smart-delay push semantics.** `delay_s` now re-checks the alarm
  state before firing — if the alarm self-resolves or is acked
  during the wait, the notification is dropped. Was previously
  unconditional, which paged operators for transient flaps that
  had already cleared.
- **Version display in footer** on both desktop and mobile shells.
  Single source of truth at `backend/_version.py`, exposed via a
  new `/api/version` endpoint.
- **Devices link** in the desktop top-right auth chip — surfaces
  `/settings/devices` (per-device push routing) without users
  having to type the URL.
- **CHANGELOG cross-reference** in the docs site Reference section.

### Changed

- **FastAPI auto-docs** moved from `/docs` + `/redoc` to
  `/api/docs` + `/api/redoc` + `/api/openapi.json`. Routes
  consistently through the `/api/*` reverse-proxy convention.
- **Footer link** swapped from `github.com/jkmesches/SentinelProject`
  (the repo is private — link 404'd for everyone except the owner)
  to the public documentation site.
- **Push routing copy** in both editor surfaces (mobile +
  /settings/devices) updated to reflect smart-delay behavior:
  *"If the alarm self-resolves or is acknowledged during the wait,
  the notification is dropped."*
- **MAINTENANCE doc** gained four new sections: performance tuning,
  rolling back a release, upgrading between versions, monitoring
  Sentinel itself, writing a one-shot data migration.

### Fixed

- **Category status colors** on the mobile home page and desktop
  stage strip fell through to `'pass'` (green) when every row was
  skip — e.g. all L1 products cascade-demoted from a single L0
  failure made the L1 dot misleadingly green. Now falls through to
  `'skip'` (gray) when nothing is actually healthy.
- **Mobile sticky header** drifted as content scrolled because
  `.mob-shell` used `min-height: 100vh` instead of fixed
  height — letting the shell grow past the viewport so the body
  scrolled instead of `.mob-main`. Now fixed-height with internal
  scroll; the header tracks correctly.
- **MkDocs strict-build** would have failed on `pygments 2.20.0`
  due to a known incompatibility with `pymdownx.highlight`. Pinned
  `pygments<2.20` in `docs-requirements.txt`.
- **Screenshot capture** initially landed `[ADMIN ONLY · sign in]`
  stubs for every admin page because the script wrote the auth
  token under the wrong localStorage key (`sentinel-token` vs the
  frontend's `sentinel.token`). Fixed; also switched mobile
  captures to viewport-only so timeline/history don't produce
  127-megabyte full-page PNGs.

### Security

- **Force-pushed history rewrite** of commit `48495a5` to remove
  un-pixelated admin screenshots containing user emails + check
  identifiers. Pixelated versions replaced them in `9ef56af`. The
  unreferenced blobs are awaiting GC on GitHub's side.

## [0.1.0] — 2026-05-19

First tagged release. Sentinel is feature-complete for the
radarca.engr.colostate.edu monitoring scope.

### Added

- **38-check monitoring inventory** spanning five stages:
  - L0 Connectivity — Origin reachable, Public dashboard page, Root
    URL (404 check), TLS certificate, Sentinel Internet, Sentinel DNS.
  - L1 Product Freshness — image manifests, scan counts, freshness
    thresholds, sub-check verdicts for 12 product types.
  - L2 Radar Scans — per-radar reconciliation between declared status
    and observed imagery; ghost-up + confirmed-down + stuck-flag detection.
  - L3 Map Overlays — Playwright-driven page-load probe of the overlay
    pipeline with cross-product parity checks.
  - L4-T1T2 Image Quality — per-radar + per-mosaic captured-PNG QC
    (coverage, autocorrelation, content extent).
- **Alarm engine** with routing rules, escalation policies, recipient
  groups (with weekly/biweekly schedules + one-off and recurring
  downtime), email + push + webhook sinks, dependency-chain suppression,
  per-step recipient dedup, ack/unack lifecycle, alarm-promote on
  duration.
- **Admin surface**:
  - `/admin/thresholds` — DB-backed threshold registry with retroactive
    reprocess (re-classifies historical check_runs under new thresholds).
  - `/admin/groups` — schedule editor (weekly / biweekly / always +
    one-off + recurring downtime), parent-chain AND-merge of group
    schedules.
  - `/admin/alerts` — routing rules editor, recipient table with
    group-based dispatch.
  - `/admin/silences` — UTC↔Local toggle, custom matcher presets, edit
    flow.
- **Web Push notifications** with per-device routing:
  - severity floor, product patterns (with L0/canary always-passed),
    on-duty schedule, delay window.
  - Settings UI at `/m/push-settings` (mobile) + `/settings/devices`
    (desktop).
  - VAPID auto-generated + persisted on first use.
- **Mobile shell** at `/m/*`:
  - Status (`/m`), Timeline (`/m/timeline`), Uptime
    (`/m/uptime` with focus mode + cascade-aware `↑` badges), Alarms
    (`/m/alarms`), History (`/m/history`), More (`/m/more`), Push
    settings (`/m/push-settings`).
  - **iOS + Android parity**: Add-to-Home-Screen on iOS Safari;
    programmatic install on Android Chrome via `beforeinstallprompt`
    capture; both platforms get the same notification + drilldown +
    uptime grid experience.
  - Service worker scoped to `/m/`, manifest with maskable icons.
- **Cascade-demote**: when an upstream dependency is unhealthy,
  downstream checks demote to `skip` with a friendly summary
  (`Upstream "X" unhealthy`) instead of painting cells red
  independently. Race-condition guards: topological stagger on cold
  start (`rank * 2s`) plus per-tick await-upstream-settled gate
  (bounded 10s).
- **Time-based sparklines**: x-axis is wall-clock time, y-axis is
  sample-arrival rate per cadence-sized bucket. When data flow stops,
  the trace falls to zero rather than freezing. Inline label
  `N/window` adapts to each check's cadence.
- **Captured-image drilldowns**: every mobile drilldown (Status,
  Timeline, Uptime, History) surfaces the most-recent L4 PNG in
  context, with a lazy-loading guard.
- **History data model** persists original status + summary under
  `payload.original_*` whenever a row is demoted, so the raw
  observation stays inspectable in the drilldown.
- **CI**: GitHub Actions workflow builds + publishes backend +
  frontend images to GHCR on every push to `main` and on every
  `vX.Y.Z` tag. Matrix build, GHA buildx cache, no manual secret
  setup. Companion `ops/docker-compose.ghcr.yml` for pull-based
  deploys.

### Changed

- **Backend error messages humanized.** `ConnectTimeout: ` → `Connection
  timed out`, `gaierror` → `DNS lookup failed`, `SSLError` → `TLS
  handshake failed`. Applied to scheduler, upstream proxy routes, and
  every check module. Original class names preserved in
  `payload.exception` for diagnostics.
- **L0 dependency tree** so a single root failure cascades cleanly:
  ```
  Sentinel Internet ─┐
                     ├─→ Origin reachable ──┬─→ Public dashboard page
  Sentinel DNS ──────┘                      ├─→ Root URL (404 check)
                                            ├─→ TLS certificate
                                            └─→ (all L1/L2/L4)
  ```
- **`/admin/alerts` clarified**: severity-vs-status cheat-sheet block,
  dropdown for custom matchers, time-of-day field hints, UTC labeling
  on every time picker.
- **Drilldown footer convention**: each mobile view's drilldown
  surfaces the two "broader" lenses (Show in Timeline / Uptime /
  History), suppressing the self-link. Cross-jumps have per-context
  time windows.
- **Desktop home left rail**: Site panel now sits above Radars, so the
  root-cause tier is at eye level.

### Fixed

- **Missed push notifications during cascading outages**: per-device
  `product_patterns` allowlists silently dropped L0 connectivity
  alarms — exactly the alarm class operators most need. L0 + canary
  alarms now bypass pattern filtering unconditionally.
- **WebGL context loss on mobile**: iOS Safari freely drops the
  context (backgrounding, memory pressure); subsequent `getLayer()`
  calls threw `this.style is undefined`. Now caught with a
  user-visible "Reload map" CTA on both mobile + desktop maps.
- **Race conditions in cascade-demote** closed via topological
  stagger + await-upstream-settled gate.
- **`/api/upstream/product_steps`** returned `500` with an httpx
  traceback on upstream timeouts; now returns a clean `502
  {"detail":"Upstream unavailable: Connection timed out"}`.
- **Day-separator on `/m/uptime`** was horizontally clipped when the
  grid scrolled; now `position: sticky; left: 0` so the
  TODAY/YESTERDAY label tracks viewport-left.
- **Time-input labeling**: every datetime-local + time picker across
  the admin surface now explicitly shows `(UTC)`.
- **Orphaned check_ids** (e.g. `layer0.net.control` after the
  Internet/DNS split) no longer ghost-appear in `/api/status`; the
  rollup now filters by the live registry. Timeline history keeps
  all rows.

### Migrations (one-shot)

- `scripts/humanize_history.py` — rewrote 2,294 `check_runs.summary`
  + 70 `alarms.message` rows that were generated under the old
  exception-class-name format. Originals stashed in
  `payload.raw_summary` / `payload.raw_message`; idempotent via
  `payload.humanized_v=1`.
- `scripts/cascade_retro.py` — applied cascade-demote to 3,212
  historical fail/error rows by walking the dep tree at each row's
  `finished_at`. Originals preserved in `payload.original_status` /
  `payload.original_summary`; idempotent via
  `payload.cascade_retro_v=1`.

[Unreleased]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.7.4...HEAD
[0.7.4]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.7.3...v0.7.4
[0.7.3]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.6.2...v0.7.0
[0.4.13]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.4.12...v0.4.13
[0.4.12]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.4.11...v0.4.12
[0.3.1]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/jkmesches/AQPI-Sentinel/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/jkmesches/AQPI-Sentinel/releases/tag/v0.1.0
