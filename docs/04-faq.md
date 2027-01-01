<!-- prose-check: mode=tech-informal headings=off -->
<!-- frontend/src/lib/faq.ts has a shorter version of these answers, shown at /faq in a running Sentinel. A correction of a fact must be made in both, and in faqArchive.ts where that replaces the answer. validation_tests/test_faq_parity.py compares only the questions. -->

# FAQ for the lab team

These answers are for the people who use Sentinel's readings. They cover what it watches, where the numbers come from, and how it decides that something is wrong.

---

## 1. What is Sentinel actually watching?

It watches the same radars and products in two independent ways.

The **display tier** is the public radarca service. Sentinel reads what a browser visiting radarca would read, without a privileged API or a feed from the radar processors.

The **backend tier** is the files that the radars and the processing write. Sentinel reads them from the main archive, and from the secondary archive for CBAND, over a read-only mount. radarca isn't involved.

The `L*` stages ask radarca, and the `LB*` stages read the files. When the two disagree, the data usually exists and something in the display tier isn't showing it. Question 4 lists the stages.

Neither tier sees inside the processing. "XSWR is not reporting" means that no new data from it reached radarca's public API or a named folder. It says nothing about the radar's hardware. A deployment without the mount runs the display tier alone, and its pages say so.

A deployment can also turn radarca off and run the backend tier alone. The answers below that mention radarca then don't apply to it, except that Sentinel still checks that radarca's web site is up. The FAQ inside that Sentinel leaves those parts out. See [Running without radarca](07-deployment-profiles.md#running-without-radarca).

## 2. Where does the data come from?

The display tier reads five public endpoints:

| Endpoint | What we take from it |
|---|---|
| `/api/radar-status/` | The status radarca declares for each radar (UP or DOWN) |
| `/api/xbandRadarImages/` | The published scans, by radar and moment |
| `/api/productDetail?file=…` | The steps and times of each product |
| `/api/imageData?file=…` | The pictures |
| The public page (Playwright) | Whether the overlays draw in a real browser |

The backend tier reads files on a read-only mount:

| Source | What we take from it |
|---|---|
| The product trees on the main archive | Whether each product is produced on time |
| The DROPS dated trees | Whether each radar's scans are arriving on disk |
| `PRODUCTS/Radar_processed/recentfiles` | Whether each radar is staged where the composite reads it |
| The composite's own output | Which radars contributed to each composite |

Scan times come from the data or the file names (e.g., `..._20260826-0049.png`), so the age of a scan is measured. A deployment without the mount runs without the `LB` stages.

## 3. How often does it check, and does that load your servers?

The checks run on schedules from 30 seconds (the internet connection) to 1 hour (certificates and slow products). Most radar and product checks run about once every two minutes, which sends radarca roughly 30 requests per minute. The six radar checks share one request for the declared status in each cycle.

The backend checks read mounted files and send radarca nothing. If our traffic is a problem, tell us, because the schedules are settings.

## 4. What do the stages mean?

| Stage | Name | Question it answers |
|---|---|---|
| L0 | Connectivity | Is the internet up, does DNS resolve, and does radarca answer? |
| L1 | Product Freshness | Does radarca have recent data of the right size for each product? |
| LB1 | Backend Products | Is each product being produced on time, according to the main archive? |
| L2 | Radar Scans | Does radarca have recent scans from each radar? |
| LB2 | Backend Radar Arrival | Is each radar's data arriving on disk? |
| LB3 | Backend Processing | Is each radar staged for the composite, is it reaching the composite, and is the QPE producer running? |
| L3 | Map Overlays | Do the overlays draw in a real browser? |
| L4 | Image Quality | Do the pictures look plausible? |
| SRV | Servers | Is each server reporting, and does it have disk space? The names and readings need a login. |

The `L` stages depend on each other. If L0 says that radarca can't be reached, the failures behind it are marked as skipped, so one fault doesn't turn the page red. The `LB` stages don't depend on radarca, because a product can exist while radarca is down.

The dashboard shows both readings of a radar or product in one row with the same scale and threshold. A deployment with one tier shows a single column.

`LB3` covers the gap between arrival and publication. A radar can arrive on disk and a product can be published on time while the product is computed from fewer radars than it should be. The composite also reads a staging folder and not the tree that `LB2` watches. In September 2026 the staging folders of three NEXRAD radars were empty for eighteen days while the composite went on publishing with six radars instead of nine. `layer3.input.<radar>` now watches those folders for all nine inputs.

A NEXRAD radar can also be down for reasons outside our feed, such as maintenance that NWS announces. When a NEXRAD check on `LB3` would fail for want of input, Sentinel reads NOAA's public Level II archive for that site:

1. If NOAA has no volume in the last hour either, the radar itself is down. The check gives a `warn` with NOAA's newest scan and the site's NWS notice from the last day, when there is one.
2. If NOAA's archive is current or can't be read, the check stays at `fail`.

After the radar returns, the `warn` holds for 20 minutes from NOAA's first new scan while our feed catches up. A composite that isn't running stays at `fail` whatever the radar is doing.

`LB3` also watches the QPE producer. That check doesn't page anyone, because nothing in the live products reads the tree it writes.

## 5. What is the difference between fail, error, warn, and skip?

| Status | Means | Example |
|---|---|---|
| pass | Checked and healthy | Scans arriving on time |
| warn | Degraded | A radar that is declared DOWN while its data still arrives |
| fail | The monitored thing is broken | A radar that is declared UP and sends no scans |
| error | We could not determine its state | A request or a file read timed out |
| skip | Not evaluated | Something it depends on is down, or there was nothing to assess |

A `fail` is about the radar or the product, and an `error` is about our view of it. A screen full of `error` means that Sentinel can't see.

There are two kinds of `skip`, and the drilldown says which one it was. In a **cascade skip**, something the check depends on is broken, so Sentinel gives no opinion. It never closes an open alarm, and the last verdict stands until a real result replaces it. In an **intrinsic skip**, the check ran and had nothing to assess, which counts as healthy.

## 6. How do you decide a radar is down?

The backend check looks for the radar's newest volume in the archive and compares its age with a limit for that radar. The radarca check compares the status radarca declares with the scans it publishes:

| Declared | Scans arriving? | Verdict |
|---|---|---|
| UP | yes | `HEALTHY` |
| UP | no | `GHOST_UP`, which the status alone would not show |
| DOWN | no | `CONFIRMED_DOWN`, a known outage |
| DOWN | yes | `STUCK_DOWN_FLAG`, an old status with good data |
| any | can't tell | `OBSERVED_API_ERROR` |

`GHOST_UP` is the verdict to page on, because the declared status hides it. With `CONFIRMED_DOWN` the outage is real, and radarca already reports it.

## 7. Why is one radar's threshold different from another's?

The check asks how old the newest scan is. That age includes the time between scans and the delay before a scan is published. The delay is roughly 300 to 500 seconds on these radars, and it differs between them.

The first limits came from the time between scans alone. XSWR scans every 120 seconds and was healthy, but its 240-second limit was shorter than the delay, so 96% of its checks reported `GHOST_UP`. The limits were fitted again in August 2026 to measured ages, and 6,406 past verdicts were corrected.

These are the default limits in seconds, which an admin can change:

| XEBY | XSCV | XSCW | XSCR | XSWR | CBAND |
|---|---|---|---|---|---|
| 300 | 660 | 720 | 780 | 660 | 1080 |

A higher limit can't hide an outage. A radar without new scans passes any limit in time, so it is only reported later.

Two rules apply to the other limits:

1. A limit is fitted to a class of radars. A limit fitted to one radar's own history would accept that radar's past faults as normal.
2. Where there isn't enough measurement to set a limit, the sub-check is left out. We don't show it as passed, because we didn't judge it.

## 8. Five radars went red at once. Is that five outages?

It is almost certainly one. Radars at Santa Cruz, Sonoma, East Bay, Coyote Valley, and Sawyer Ridge don't fail in the same second. The likely cause is a network link, a mount, or a server that they share.

In the 14 days to August 25, 2026, 80.2% of all `GHOST_UP` readings came while four or five radars were silent together, and 2.8% came from one radar alone. In the clearest case, four sites went silent in the same second and returned 79 hours later in the same second.

A fleet check recognizes this and raises one alarm for the group when at least four of the five X-band radars are unhealthy. The radars keep their separate verdicts. CBAND isn't counted, since it is a different band at a different site, and a failure of one radar still sends its own alert.

## 9. Can a past verdict change? Is the history trustworthy?

A past verdict can change. When a threshold is corrected, an admin can judge the old runs again with the new value, so that the record shows our best current understanding.

The history stays trustworthy because of three rules:

1. The measurements, such as the number of scans and the time of the newest one, are never changed.
2. The original verdict and the threshold behind it stay in the record.
3. A run without any data is never reclassified.

In August 2026, 231,430 runs were judged again and 6,406 changed from `GHOST_UP` to `HEALTHY`. No rows were deleted, and the 79-hour outage is still recorded in full.

## 10. Who gets alerted, and how do I stop being paged for something I know about?

The severity of an alarm decides what happens:

1. A `fail` or an `error` needs action. It becomes critical after 30 minutes if nobody acknowledges it.
2. A `warn` needs attention. It shows on the pages and doesn't page anyone.

Recipients, escalation steps, and on-call schedules are under `/admin/alerts` and `/admin/groups`, along with quiet hours and the routing for each phone.

Acknowledge an alarm to stop its messages. That stops them on all channels and for the whole team, because the person who acknowledges it takes it over. Removing the acknowledgment starts them again.

Use a silence (`/admin/silences`) for planned work. It covers the check for the whole window, however often the alarm opens and closes. Silenced alarms still show on the dashboard and stay in the record. If an alarm looks wrong, please report it, since the cause may be a threshold that needs fixing.

An admin can also turn the messages off for a whole tier, such as new backend mounts that are still being tuned. The alarms still open, show on the timeline, and count in the daily report. The record says where each message would have gone.

Some alarms never send a message:

1. The three NEXRAD radars (KBBX, KDAX, and KMUX), because nobody here can act on them. The set is `NEXRAD_RADARS` in `config.py`.
2. A new check on trial, for its first 14 days on a deployment. An alarm that opens in those days stays quiet until it closes. The list is `RECORD_ONLY_TRIAL_CHECKS` in `config.py`.

These alarms show on the dashboard and the timeline, and their steps are logged as `record-only`.

---

## 11. What happens to an image between its publication and a verdict appearing?

| Step | What happens |
|---|---|
| 1. Resolve | Find the newest picture of the radar or the product. |
| 2. Read | Read it from the archive, or from radarca without a mount. |
| 3. Archive | Store it under its SHA-256 hash, so identical pictures are stored once. |
| 4. Tier 1 | Measure its coverage, intensity, structure, and perceptual hash. |
| 5. Tier 2 | Run the detectors on those pixels. |
| 6. Compare | Compare its hash with the last run to catch a stuck feed. |
| 7. Verdict | Take the worst result. A result that isn't on the OK list gives a `warn`. |

Tier 1 records what the picture is and has no thresholds. Tier 2 decides whether that is a problem. When a threshold turns out to be wrong, the judgment can be repeated on the stored measurements without reading a picture again.

!!! note
    Image checks give a `warn` and never a `fail`. Sentinel can't tell an artifact from unusual weather, so a strange picture is a reason to look at it.

---

## 12. What tests do you actually run on the image itself?

### Tier 1 measurements

A pixel counts as active when its alpha is above 10. These values are recorded for each picture:

| Measurement | What it captures |
|---|---|
| Coverage | The share of the picture that has data |
| Intensity | The mean and spread of the brightest channel |
| Top three intensity bins | Where the intensities gather, in 16 bins |
| Autocorrelation | Whether neighboring pixels agree, as weather does and noise doesn't |
| Perceptual hash | Whether two pictures look the same (a 16×16 pHash) |
| SHA-256 and size | Whether two files are the same |

### Tier 2 detectors

| Detector | Trips when | What it catches |
|---|---|---|
| Saturation | One color holds over 40% of the active pixels | A stuck color map or an encoder fault |
| Speckle | Over 35% of the active pixels have no active neighbor | Noise that looks like data |
| Range ring | A ring stands out by over 0.80 times the median across 50 range bins | Rings from calibration or clutter filtering (X-band only) |
| Frozen frame | The perceptual hash matches the last run | A feed that publishes the same picture again |

The saturation threshold is set per product. A forecast field such as water depth often has over 40% of its pixels in one color when nothing is wrong, and radar reflectivity doesn't.

### Product checks

The L1 check of a product also makes sure that its picture exists, that it is a PNG, and that it isn't too small for that product. That shows whether a file arrived, and L4 shows whether the picture looks right.

---

## 13. Why do image checks so often say "quiet" or "low coverage" instead of pass or fail?

These results mean that a detector ran and the picture gave it too little to judge. They count as healthy:

| Verdict | Means |
|---|---|
| `OK_SAME_FRAME` | There is no new picture since the last check. |
| `QUIET_LOW_COV` | Coverage is below 5%. Pictures of a clear sky look alike, and the feed isn't stuck. |
| `QUIET_SLOW` | The product updates more slowly than we check it, so repeats are expected. |
| `OK_LOW_COV` | There are too few pixels to judge saturation. |
| `TOO_SPARSE` or `EMPTY` | There are too few active pixels for the detector to run. |

The first version didn't have them. Sentinel checks more often than pictures are published, so the frozen frame detector often compared a picture with itself and called it frozen. Comparing the source first took the count of frozen frames from 13,837 to 263 in August 2026.

!!! note
    The record keeps the result of each detector, with the reason when it gave no judgment.

---

## 14. Do you keep the images? Can I see what Sentinel actually saw?

Yes. The pictures that the image checks evaluate are stored. Clicking a cell in the timeline shows the picture behind that verdict, even after the original is gone.

A file is named by the SHA-256 hash of its own bytes, under `archive/<first two characters>/<hash>.png`. That has three effects:

1. A damaged file no longer matches its name, so damage can be found.
2. Identical pictures are stored once.
3. A verdict always points at the same bytes.

One index goes from the hash to the picture's details, and another goes from the source path to the hash. The map uses the second one to replay past frames from our own copies.

---

## 15. What does the daily report tell me that the dashboard does not?

The dashboard shows what is true now. The daily report shows what happened over a day, and how much of it we could see.

The report has a row per radar and product with the availability, the time it was offline or degraded, the outages, the short interruptions, and the failures that the declared status hid. The conclusive share at the bottom is the part of the day when Sentinel could form an opinion. If it is 93%, the other 7% is unknown.

A row is based on one of three sources, which an admin picks under `/admin/digest`:

| Source | Based on |
|---|---|
| `frontend` | The `L*` checks, which read radarca |
| `backend` | The `LB*` checks, which read the files |
| `combined` | Both, by the minute. A minute is bad if either one says so. |

The default is `frontend` where Sentinel reads radarca, and `backend` where it doesn't. A radar or product can also be left out of the report, such as a radar that is offline for a season.

---

## What Sentinel does not do

It doesn't judge the scientific quality of radar products. The image checks catch gross faults (e.g., a saturated, frozen, or empty picture), and they miss calibration errors and small biases. It doesn't see inside the processing either. It can say that the composite was built without XSCR, and it can't say that the composite is wrong.

It watches the three NEXRAD sites only where their data enters the AQPI composite. It can't tell whether a single radar stopped or the pipeline stopped publishing it, though comparing several radars separates the two (question 8). Its history is only as good as its thresholds, which are reviewed and corrected over time.
