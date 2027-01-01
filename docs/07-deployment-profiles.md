# Deployment profiles

One image, more than one radar network. `SENTINEL_PROFILE` selects which.

Unset or `aqpi` is the AQPI network, monitored through radarca — every
deployment before v0.6.0, unchanged. `xqpi` is the FLOW radar at JPL,
published to a secondary archive filesystem tree.

An unrecognised value **refuses to start**. An instance quietly watching the
wrong radar network is worse than one that will not boot.

---

## Why this is not just a config file

FLOW differs from AQPI in the way that matters most: **nothing serves it over
HTTP.** There is no radarca in front of it. Products land on a filesystem tree
and that is the whole delivery path.

So roughly two thirds of the check stack has no subject under `xqpi`. A check
with no subject does not go quiet — it fails every cycle, forever, and L0
failures cascade-suppress the backend checks that *are* working. The profile
therefore decides which checks exist at all, not merely what they point at.

| | `aqpi` | `xqpi` |
|---|---|---|
| checks registered | 84 | 9 |
| stages | L0, L1, L2, L3, L4, LB1, LB2, LB3 | L0, LB1, LB2, LB3 |
| display tier | radarca + radar-display | none |
| tilt tree (`TILT_TREE`) | `htdocs` under `SENTINEL_BACKEND_ROOT` | none; needs `SENTINEL_TILT_ROOT` |
| products | 13 | 4 |
| radars | 6 monitored (9 drawn) | FLOW |
| freshness basis (products, LB1) | file mtime | the observation time the data declares |
| freshness basis (radar arrival, LB2) | the observation time the data declares | the observation time the data declares |

---

## What a profile owns

A profile is a module under `backend/profiles/`. It is **pure data and must
not import `config`** — `config` imports it, so the dependency runs one way.

`config.py` rebinds these when a profile supplies them:

| Name | What it decides |
|---|---|
| `PRODUCTS` | the product table, wholesale |
| `RADAR_FOLDER`, `RADAR_SILENT_FAIL_S` | radars and their silence limits |
| `RADAR_META_OVERRIDE` | map geography; **replaces** the built-in table rather than adding to it |
| `SITE_NAME`, `DATA_SOURCE` | what the UI calls this deployment and its source |
| `HAS_RADARCA` | whether products and radars are read from radarca, which gates whole check families |
| `HAS_DISPLAY_SERVERS` | whether the network has radarca's and radar-display's web servers, which the tilt pictures and the checks of those servers need |
| `PRODUCT_IMAGES_PREFIX`, `RADAR_DATED_TREE` | where published files live |
| `LB1_FRESHNESS`, `LB2_FRESHNESS` | how freshness is derived (see below) |
| `COMPOSITE_EXPECTED_RADARS` | which radars LB3 expects in the composite receipt, and the directory each appears under |
| `COMPOSITE_RECEIPT_ALT` | a second receipt this profile writes but does not monitor |
| `DROPS_TREE` | the QPE producer's output tree, or `""` for a profile with no such step |
| `HOME_VIEW`, `MAP_OVERLAYS`, `COMP_EXTENT` | the map |
| `PRODUCT_LABELS` | picker labels, when the product ids are not AQPI's |

Everything the frontend needs is served on `/api/version`, so the UI adapts
from one source rather than carrying its own copy of the answer.

---

## Adding a profile

1. Write `backend/profiles/<name>.py` as pure data.
2. Add the branch in `config.py` and the name to the error message.
3. Run `validation_tests/test_profiles.py`. It asserts the AQPI default is
   untouched, that the new profile registers only checks it can observe, and
   that every radar it monitors has map geography.

The test is the point. It loads each profile in a subprocess — `config` reads
the environment at import time, so one interpreter holds one profile — and
checks **both** directions: that nothing inapplicable survives into the new
profile, and that nothing the existing one relies on was gated away. The second
is the dangerous direction, because nothing turns red.

---

## Running without radarca

An `aqpi` deployment that mounts the archive can stop reading radarca. Set `SENTINEL_RADARCA_ENABLED=0` in its env file and restart the backend. The backend refuses to start with this setting when `SENTINEL_BACKEND_ROOT` is unset, because radarca would then be the only source of products and radar images.

The checks that read products, radars, map layers, and streams from radarca are removed, and their open alarms are closed at the next start. Their history stays. Three checks remain, which ask whether radarca's web server answers, whether its public page loads, and whether its certificate is valid. No product or radar is judged by them. The tilt pictures come from radar-display, so they stay on the map, as does the check of radar-display's certificate.

The daily report then reads every radar and product from the files, whatever source was saved for it. The links to radarca leave the pages and the alert emails, except in an alarm about radarca itself. A picture that isn't in the archive gives a 404 instead of a request to radarca.

Before you turn it off, check three things:

1. Set `SENTINEL_SSCB_ROOT` as well, or the C-band radar has no check of its arrival.
2. Alert routes, silences, and phone settings that name the stages `L1`, `L2`, or `L3` no longer match anything. Point them at `LB1`, `LB2`, and `LB3`.
3. Saved thresholds for the removed checks are kept, but they do nothing. The thresholds page hides them.

If radarca's server is shut down for good, the three remaining checks will fail and open alarms, so silence them.

Set it back to `1` and restart to undo this.

---

## Two stacks on one host

An XQPI stack can run on the Docker host of an AQPI one. It uses the same
`ops/docker-compose.ghcr.yml` with `ops/docker-compose.xqpi.yml` on top, and an
env file of its own:

```bash
docker compose -f ops/docker-compose.ghcr.yml -f ops/docker-compose.xqpi.yml \
    --env-file /path/to/xqpi/.env.prod up -d
```

The override renames everything that is global to the Docker daemon (the
project, the three containers, the pinned volumes and the network), moves the
host ports to 8001 and 3001, and defaults `SENTINEL_PROFILE` to `xqpi`. Every
other setting comes from the base file, so the second stack gains each new
setting with the release that adds it. A hand-made copy of the base file did
not: it fell behind by several settings, and a source label set in its env file
had no effect because the copy never passed it to the container.

`validation_tests/test_compose_parity.py` renders both stacks and fails when
they share a container, volume, network or host port. A shared volume name
would give both stacks one Postgres data directory. The test also fails when
the two backends differ in their environment names, mounts or user.

The env file names its own stores, labels and backup folder. Labels copied
from the AQPI stack's file are wrong for XQPI, whose tree is on a different
share.

`ops/upgrade.sh` upgrades both stacks together. A run syncs the checkout the
script comes from, so install a root-owned copy outside it and check before the
first real run:

```bash
sudo install -o root -g root -m 0750 /srv/aqpi-sentinel/ops/upgrade.sh /srv/upgrade.sh
sudo /srv/upgrade.sh --check
sudo /srv/upgrade.sh
```

The check renders both stacks from the target revision and stops on a shared
name or source tag, a missing database or store volume, or a bind-mount source
that is missing or empty. It also lists the backup commands it will run and what
the prune would remove. A real run pulls first, then dumps both databases,
syncs the checkout and recreates both stacks at once, so each stack is down only
while its containers restart. It prunes only once every container, HTTP endpoint
and `layer0.self.disk` check passes, and after a failure it prints the commands
that return each stack to the compose files and image it ran before. The
defaults are `/srv/aqpi-sentinel` for the checkout and
`/srv/xqpi-sentinel/.env.prod` for XQPI's env file, and every run is appended to
`/var/log/sentinel-upgrade.log`.

---

## How a check is excluded

Two mechanisms, and only one of them is a guarantee.

`backend/checks/__init__.py` skips importing the modules in `config.RADARCA_ONLY_MODULES` when `HAS_DISPLAY_SERVERS` is false. That is an optimization.

`registry.register()` **refuses** a check whose defining module is in that list when `HAS_RADARCA` is false, except for the checks in `RADARCA_SITE_CHECKS` where the network has radarca's web server. That is the guarantee, and it is enforced at the one place every check passes through.

Both exist because the import skip is not sufficient. "This module is not
imported" is a property of the whole import graph, not of the gate: `prewarm.py`
imports `layer2_radar` at module scope for one constant, which executed its
registrations regardless and put two permanently-failing checks into a live
XQPI instance with the gate apparently in place.

Declined checks are recorded in `registry.DECLINED` rather than vanishing, so
*why is this check missing* has an answer.

!!! warning "A check in neither list is never imported"
    `_ALWAYS` in `backend/checks/__init__.py` holds modules that read the
    filesystem or the host; `config.RADARCA_ONLY_MODULES` holds those that talk
    to the display tier. A module in neither is silently absent —
    `test_profiles.py` fails on that rather than letting its checks go quiet.

---

## Freshness: where mtime is a sound basis, and where it is not

On the main archive, mtime means what it says. Measured across all 31 frames of three
products: every frame is written 2.25–2.48 min after its own declared time,
with 0.04–0.18 min of spread. A fixed publish latency.

On the secondary archive it does not, for two separate reasons:

- a root **gzip sweep** rewrites the archive daily around 07:25 UTC, touching
  the current day's directory too;
- the publisher **re-touches its newest frame** each cycle. Observed during a
  two-hour stall: newest frame mtime 1 minute old, declared timestamp 121
  minutes old.

The second is the subtle one. It leaves newest-by-mtime and newest-by-filename
pointing at the **same file**, so comparing those two finds nothing while mtime
reads minutes and the data is hours stale.

!!! danger "Comparing newest-by-mtime to newest-by-filename is not a test for masking"
    It was used as one, on both deployments, and it would have passed on a
    product that was two hours stale. The test that discriminates is the
    per-frame offset between mtime and declared time: re-touching puts the
    newest frame's offset near zero and scatters the rest.

So `xqpi` reads the observation time the data declares — the manifest's
per-step timestamp for products, the filename for raw volumes. That also
sidesteps the orphans these trees accumulate: the published directory keeps
frames the rolling window never reclaims (26 files against a manifest of 14–15),
so **the manifest is the product and the directory is a cache with litter in
it.** The same applies when measuring these trees: iterate the manifest, do not
glob the directory.

### `aqpi` LB2 also reads the declared time — for a different reason

As of 2026-10-05 `aqpi` sets `LB2_FRESHNESS = "filename"` too, so the table
above splits. The reason is **not** the one above. On AQPI's raw arrival trees
mtime is sound: declared and mtime ages agreed within about half a minute when
measured. The problem is what else is in those directories. Each carries
126–149 **in-flight dotfiles** at any moment, and a newest-by-mtime read lands
on one of those rather than on a completed volume — so the basis changed to
one that cannot see a partial write, because the pattern is anchored at the
start of the name and a dotfile cannot match it.

The two profiles therefore arrive at the same basis from opposite directions:
`xqpi` because mtime lies, `aqpi` because mtime is honest about the wrong file.

### The pattern is per radar, not per profile

`RAW_VOLUME_TS_RE` is a dict keyed by radar id, and every radar in
`RADAR_FOLDER` must have an entry — `config.py` raises at import if one is
missing, because a gap would otherwise surface once per cycle as a broken
mount rather than as the config error it is.

It has to be per radar because AQPI's two producers name their files
differently and nothing reconciles them:

```
aqpi.scvw-20261005-162541_317_2_2_PPI.netcdf   the five X-bands
AQPI.SSCB_20261005_162356.nc                   CBAND
```

Lowercase against uppercase, hyphen against underscore. A single pattern
fitted to the X-bands matched **0 of 295** CBAND files, and an unmatched
directory makes LB2 report "no data directory for the current UTC day"
against a directory full of current data.

---

## LB3: the gap between arrival and publication

LB2 says a radar's data is landing. LB1 says a product is publishing on time.
Both can be green while the product is quietly computed from fewer radars than
it claims, and until 2026-10-05 nothing in Sentinel looked in between.

Three checks live there, and they are deliberately routed differently.

### Composite input staging (one per staging directory, paging)

`layer3.input.<radar>` reads `COMPOSITE_INPUT_TREE`
(`PRODUCTS/Radar_processed/recentfiles`), which the composite owner confirms is the
only place the composite reads its radar volumes from. Nine directories, one
per input: the five X-bands, SSCB, and the three NEXRAD sites.

It exists because the two checks either side of it can both be green across a
real break. The measured case is NEXRAD: for eighteen days from 2026-09-17 the
KBBX/KDAX/KMUX staging directories held **zero files** after a main archive reboot left
`ldm` stopped, and the composite published from six radars instead of nine with
nothing in Sentinel able to say so.

An earlier version of this page offered XSCW instead, on a staging reading from
2026-10-12 paired with a `layer2.backend.XSCW` pass from 10-08. Four days apart
is not a conjunction; re-measured, XSCW was simply down and every stage
reported it correctly.

The two trees hold different **objects**, not just different paths:

| Tree | Read by | Holds |
|---|---|---|
| DROPS dated tree | `layer2.backend.<radar>` | one PPI **sweep** per file, at one elevation |
| `recentfiles` | `layer3.input.<radar>` | an assembled **volume** (`#sweeps = 4`) |

So the two freshness numbers are not two views of one quantity, cannot be
reconciled, and must not be used to sanity-check each other — a discrepancy
between them is structural. What that does **not** license is locating a break:
reading "sweeps present, volumes absent" as a broken assembly step requires
both readings to come from the same moment. The site codes differ as well
(`swyr` in the dated tree, `XSWR` in staging), so nothing can join the trees by
name.

| Sub-check | Means |
|---|---|
| `A_staged` | at least one volume is staged. Empty is the headline failure — the composite has nothing to read |
| `B_fresh` | how old the newest staged observation is. **Not assessed at all** until a band exists — see below |

`B_fresh` has **no band**, and the sub-check is absent from the result rather
than set to a passing value — "we did not judge this" and "we judged it
healthy" are different claims. The age is still recorded in the payload and the
metric, which is what a band will eventually be fitted from, and setting
`composite_input_stale_warn_s` (here or in the admin panel) switches the
sub-check on.

It shipped with a uniform 900 s for about an hour, described as a ceiling. It
was measured the same afternoon and was wrong twice over: too tight, with 45 s
of headroom over the worst observation in a five-minute window, and the wrong
*shape* — one number across three delivery mechanisms.

| Class | Radars | Newest-declared age, max observed |
|---|---|---|
| X-band | XSWR, XSCR, XEBY | 323–440 s |
| C-band | SSCB | 516 s |
| NEXRAD | KBBX, KDAX, KMUX | 826–855 s |

Since `alerts.yaml` routes `stage: LB3` to the standard policy with hourly
repeats, a uniform 900 s would have been three recurring *pages*, not dashboard
noise. The replacement must be per class and must come from hours rather than
minutes — NEXRAD arrives in bursts, and ten ticks cannot bound a bursty tail.

Three further properties worth knowing before changing it:

- **An unreadable directory is OUR fault, not the radar's.** Entries that match
  no pattern produce an `error` naming the pattern, never "nothing staged".
  Reporting our blindness as the subject's outage is what once rendered a CBAND
  directory holding 295 current files as "no data directory".
- **The alarm is gated on LB2, the observation is not.** XSCV's staging
  directory is correctly empty because the radar is down, so the check carries
  `alarm_only_depends_on = [layer2.backend.<radar>]` — the fail stays recorded
  and true, and only the page is suppressed. `depends_on` would demote the
  result to `skip` and throw away a reading we took. The conjunction that
  matters is LB2 **pass** plus staging **empty**. The three NEXRAD sites have
  no LB2 check and so gate on nothing.
- **This tree retains about an hour.** Once staging stops the evidence ages
  out, so "empty" is a terminal state and not an age — the check cannot tell
  "stopped 70 minutes ago" from "stopped three days ago", and says nothing that
  implies it can. A look-back past the retention would find nothing and must
  never be read as staleness.

It also records `staged_skew_s`, the gap between what the newest file
**declares** and when it was **written**. Not judged — recorded, because it is
the only quantity that separates a producer that has stalled from one replaying
old scans into a fresh file, and because conflating a file's mtime with its
declared observation time has now cost three wrong conclusions in this project.


### Composite participation (one per radar, paging)

Two sources, and the better one answers a stronger question.

**Primary — the composite's own per-run log** (`COMPOSITE_RUN_LOG_DIR`, in
practice `PRODUCTS/Composite_QPE/log_SRI`). One file per run, ~720/day,
retained about 7 days, with a block per radar the composite actually processed:

```
************************** RADAR: XEBY **************************
filename: .../recentfiles//XEBY/XEBY_volume_20261005-170754_drops.nc
GetNetCDFdim: #radials = 2719  #gates (rangebins) = 675  #sweeps = 4
radar height = 608.7m
radar lon, lat = -122.062,37.8156
startDateTimeScan  = 2026-10-05T17:07:54Z
endDateTimeScan    = 2026-10-05T17:12:00Z
secondsStarttoEnd = -246
```

`GetNetCDFdim` with real dimensions means the composite **opened the file and
read its header**, so a block is evidence of *ingestion*. That lets the check
say "in composite" rather than "offered to" it, and it exposes a third state
the receipt could never see: a block present with **no** dimensions means the
composite tried this file and failed on it — worse than absence, and reported
separately as `NAMED BUT NOT READ`.

These files are written once per run, 120 s apart, so **reading the
second-newest is always a complete file.** That retires the torn-read problem
rather than defending against it. The cost is up to ~240 s of reporting lag
against a 900 s band, accepted deliberately: a late correct answer beats a
prompt one computed from half a file.

!!! warning "`secondsStarttoEnd` is an age, despite its label — settled by measurement"
    Read literally the field is start-minus-**end-of-scan**, i.e. a scan
    duration, and a band fitted to an age would be measuring the wrong
    quantity. It was settled four ways:

    1. `endDateTimeScan` is **identical across every radar within a run**
       (120/120 runs), so it is not read out of any file.
    2. It equals the run's target time taken from the filename (120/120).
    3. `secondsStarttoEnd` equals `start - end` exactly (687/687 blocks).
    4. The clincher — XSWR across three consecutive runs has an **identical
       scan start**, an end that advances with the run, and a value growing by
       exactly the sample interval. A scan *duration* cannot grow while the
       scan is unchanged. The start is frozen because it is the same stale
       file being re-blended, and the age increases by precisely the run
       interval.

    So the label is wrong and the quantity is right. The check still derives
    an age independently and **flags a disagreement** — kept not because the
    question is open but because it costs nothing and guards against the log
    format changing under us, which is a different risk from the one it was
    built for.

**Fallback — the input receipt** (`COMPOSITE_RECEIPT`), and it answers
**presence only**. Used when the run-log directory is absent or unreadable,
and tagged in `payload.participation_source` rather than substituted silently,
because the two sources support different claims. It records **intent, not
outcome**: the
driver writes it and reads it back, so it says what `ls -1rt | tail -1`
selected. Its file shape has three hazards, each of which would break a
plausible parser — the radar is spelled three ways inside the filename while
the directory is uniform (so identity comes from the directory),
`recentfiles//XSCR` carries a real double slash, and the timestamp separator
differs by convention. And it is truncate-then-append with no rename:

```sh
echo "Radar files for composite:" > $filelist          # truncates
ls -1rt .../$radar/*_drops.nc | tail -1 >> $filelist   # appends, per radar
```

A read landing in that window sees a short file, and the bias is **not
random**: the appends run X-band, then NEXRAD, then SSCB, so a torn read
systematically under-reports CBAND. Completeness cannot be judged from the
content — a complete file and a nearly-complete one differ by exactly the line
you would look for — so a settle window covers *arrived mid-write* (where the
mtime is momentarily stable between appends, and a bracket is blind) and a
stat bracket covers *the write started during our read*. The 5-minute alarm
hold-down is the third layer.

!!! danger "The two sources have different zero points, so the fallback does not band"
    The run log references `endDateTimeScan`, which equals the run's **target**
    time (verified 120/120 runs). The receipt's only available reference is its
    own mtime, and it is written when the loops run — at processing **start**,
    about one cycle later. The composite's own filenames show the gap: target
    `17:12:00` against `startproc 17:14:01`, 121 s later.

    Measured across 13 receipt versions, receipt-derived ages run **+102 to
    +148 s** above log-derived ages for the same radars (XSCV +148, XSWR +102,
    XSCR +115, XEBY +118, SSCB +114). Banding both bases at one 600/900 would
    make the fallback path silently ~115 s **stricter** for identical
    underlying staleness — a row would drift toward `warn` purely because the
    check fell back, with nothing having changed about the composite. That is
    the same class of error as judging XEBY by XSCR's cadence, one layer up.

    So `B_fresh` is **not assessed** on the receipt. `A_included` still works
    perfectly, because membership does not depend on a reference time at all.
    The check degrades to the weaker *question* rather than to a
    differently-calibrated answer to the stronger one — the same principle as
    the "offered to" versus "in composite" wording.

### One uniform band, and why per-radar was wrong

`COMPOSITE_CONTRIB_WARN_S = 600`, `COMPOSITE_CONTRIB_FAIL_S = 900`. Not per
radar — that was the first design and measurement killed it. Over 2 complete
days, 1,440 runs, 8,298 contributions:

| radar | present | p50 | p90 | p99 | max | fires at the derived band |
|---|---|---|---|---|---|---|
| XSCR | 100.0% | 202s | 260s | 263s | 403s | **0.00% — can never fire** |
| SSCB | 100.0% | 320s | 408s | 464s | 1424s | 0.07% |
| XSWR | 97.8% | 171s | 4880s | 76376s | 83696s | 16.62% |
| XSCV | 97.0% | 111s | 204s | 71153s | 71153s | 4.94% |
| XEBY | 96.2% | 249s | 321s | 2829s | 3983s | 4.11% |
| XSCW | 85.2% | 206s | 64779s | 64828s | 64828s | 25.26% |

A band of *that radar's silence limit + a pipeline budget* is **blind on
XSCR** — max 403 s against a 1,080 s limit, on the one radar that is never
late — while firing on a quarter of XSCW's runs. The derivation was
principled; its input was not. `RADAR_SILENT_FAIL_S` was fitted to radarca
*reporting* cadence, so building a composite-ingestion band on it is a
borrowed figure one level removed from what it describes.

A percentile band is worse: 2× p90 hands XSCW a **36-hour** limit, because its
p90 *is* the pathology. A percentile band fails exactly when the tail is the
fault.

**The per-radar variation is the signal.** A band tuned to each radar's own
history would silence precisely the radars that misbehave — it would encode
XSCW's 18-hour staleness as normal for XSCW. Under one uniform band XSCR and
SSCB stay quiet because they are never stale, and XSWR/XSCW/XSCV are loud
because they are. 900 s sits in the thinnest part of the pooled distribution
(`[600,900)` holds 0.39%) and clear of the healthy mode.

!!! note "The ~8% fire rate measures the C-band producer host, not this threshold"
    The composite applies **no staleness guard** to its radar inputs
    (`ls -1rt | tail -1`, any age), which is how an 18-hour-old volume gets
    blended into a composite reporting itself current. Add the guard and the
    tail disappears and these alarms stop. The rate is the detector reading
    the defect it was built to detect — not a number to tune away.

    Read it as 8% of **(run × radar) pairs**, not of distinct staleness
    events. The same stuck file is re-blended every cycle until something
    replaces it — XSWR's `22:10:40` volume was still being picked up three
    runs later with an identical start time and an age growing by exactly the
    run interval. One stuck file therefore inflates the rate by however many
    cycles it survives, so 8% is *not* 8% of composites being independently
    wrong. It is also a direct argument for the hold-down: without a
    persistence requirement a single stuck file would page every cycle for as
    long as it stayed stuck.

### Why NEXRAD is not in the expected set

The driver's own arrays intend nine inputs:

```sh
radarX=("XEBY" "XSCR" "XSCV" "XSCW" "XSWR")
radarS=("KBBX" "KDAX" "KMUX")
radarC=("SSCB")
```

The three NEXRAD directories under `web-files/NEXRAD_L2` **do not exist at
all**, and their `recentfiles` trees hold zero files. That predates the 13 days
the rotated log covers, so it is a standing condition rather than an incident.

Deriving `expected` from those arrays would make the check fire immediately and
permanently from its first cycle — which is how a check becomes one people
learn to scroll past, the exact failure we were repairing in LB2. So
`COMPOSITE_EXPECTED_RADARS` is an explicit list of the radars a profile
monitors for arrival **and** the composite is configured to include. Whether
S-band input is still intended is a real question for the AQPI team, raised
separately rather than answered by a monitoring threshold.

`xqpi` excludes `KSOX` and `KVTX` for a different reason: they *are* in its
receipt, as 2026-09-17 volumes being consumed 18 days later by a composite that
applies no staleness guard to its radar inputs. Sentinel does not monitor
either radar's arrival, so it has no band to judge them by and no business
opening an alarm it cannot characterise. The stale volumes are a real finding;
they belong in a report to the composite's owner, not in a check that fires
forever.

### The QPE producer (one check, informational, non-paging)

`DROPS` holds `Gen_X-band_QPE.py`'s output, and nothing in the live product
chain reads it. LB2 used to point there by mistake, which is how one dead
script read as five radar outages for twelve hours. The lesson is not "stop
watching DROPS" — it is **watch it at the right severity**.

So the check caps its own status at `warn` (which maps to `info` and is never
auto-promoted, where a `fail` is promoted to critical after 30 min), *and*
`alerts.yaml` routes its check id to a non-escalating policy. Two independent
statements of one intent, deliberately: whichever a future editor removes, the
other still holds. The summary states the real duration in words, so the row is
never gentler than the fact.

One check for the whole producer rather than one per folder — the folders
freeze together because it is one process, so per-folder rows would be five
restatements of one fault.

---

## Figures carry their provenance

`backend/profiles/xqpi.py` tags every constant:

- `[M]` measured here, against the live tree or the files' own headers
- `[V]` taken from the survey **and** independently reproduced here
- `[Q]` taken from the survey, not independently checked

This exists because a borrowed number and a measured one are indistinguishable
once both are constants in a file. A `max 12 min` quoted from a survey sat
thirty lines from a 28-minute gap measured directly, in the same file, and the
two were never read against each other.

Tagging also made the set enumerable, which surfaced that the untested figures
were **exactly the four thresholds that gate alarms** — the interesting values
had been checked and the load-bearing ones had not. Characterise a threshold
before the check that consumes it exists: afterwards it costs a reprocess of
every stored verdict, and an explanation of why last week's alarms were wrong.
