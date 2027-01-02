# Environment variable reference

Every `SENTINEL_*` and `POSTGRES_*` env var Sentinel reads, in one
table. For the narrative version with "when you'd change it"
guidance, see [`02-deployment.md` § Environment
variables](02-deployment.md#4-environment-variables).

Canonical source is `ops/.env.prod.example` — if this table drifts
from that file, the file wins.

---

## Postgres

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `POSTGRES_USER` | no | `sentinel` | Database role. |
| `POSTGRES_PASSWORD` | **yes** | — | DB password. Compose fails fast without it. Use 48+ random chars. |
| `POSTGRES_DB` | no | `sentinel` | Database name. |

The first compose start writes these into the Postgres container.
**Changing `POSTGRES_PASSWORD` after first start** requires either
restoring from backup with the new password or rotating it manually
inside Postgres.

---

## Backend runtime

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SENTINEL_DB_URL` | no | computed from `POSTGRES_*` | asyncpg connection string. Override only for non-standard setups (external DB, custom auth). |
| `SENTINEL_PROFILE` | no | `aqpi` | Which radar network this instance watches. `aqpi` monitors AQPI through radarca; `xqpi` monitors the FLOW radar off a secondary archive filesystem tree and registers only the filesystem checks. **Any other value refuses to start** — an instance quietly watching the wrong network is worse than one that will not boot. See [Deployment profiles](07-deployment-profiles.md). |
| `SENTINEL_BASE` | no | `https://radarca.engr.colostate.edu` | The monitored upstream's root URL. Unused under `SENTINEL_PROFILE=xqpi`, which has no HTTP display tier. |
| `SENTINEL_RADARCA_ENABLED` | no | `1` | `0` stops reading products and radars from radarca. It needs `SENTINEL_BACKEND_ROOT`, and the backend refuses to start without it. See [Running without radarca](07-deployment-profiles.md#running-without-radarca). |
| `SENTINEL_API_HOST` | no | `0.0.0.0` | Listen address inside the container. |
| `SENTINEL_API_PORT` | no | `8000` | Listen port inside the container. The compose `ports:` block maps this to the host. |
| `SENTINEL_LOG_LEVEL` | no | `INFO` | Python log level. `DEBUG` is loud (every probe). |
| `SENTINEL_ARCHIVE_ENABLED` | no | `1` | Persist L4 captured images. `0` to disable. |
| `SENTINEL_ARCHIVE_ROOT` | no | `/data/archive` | Mount path. Volume-mapped from `sentinel_archive`. |
| `SENTINEL_ARCHIVE_RETENTION_DAYS` | no | (blank = permanent) | Delete archived PNGs older than N days. |
| `SENTINEL_STORAGE_MARKER` | no | (blank = none) | A plain file name each store (archive and cold) must hold at its root before the backend writes there. Set it when the stores are on a share, so a share that failed to attach is never filled from the local disk; `layer0.self.disk` fails with "NOT ATTACHED" while a store lacks it. A name with a slash, `.` or `..` refuses to start. |
| `SENTINEL_STORAGE_GID` | no | `1000` | Numeric id of the backend's primary group (compose `user: 1000:<gid>`), so it can create folders in group-writable store folders on a share. A primary group, because an NFS server that looks groups up itself ignores a client's extra groups. Read by compose, not the backend. A group name stops the container from starting, since the image cannot resolve it. The default is the user's own group. |
| `SENTINEL_COSMOS_SKILL_ENABLED` | no | `1` | Switch for the daily CoSMoS skill score ([CoSMoS skill score](08-cosmos-skill-score.md)). It runs only where `SENTINEL_BACKEND_ROOT` is set and the profile runs CoSMoS (not `xqpi`). Set `0`, `false`, `no`, or `off` to turn it off. |
| `SENTINEL_PREWARM_ENABLED` | no | `0` | Continuously capture **every** published moment and tilt, rather than only what someone has looked at. See the warning below before enabling. |
| `SENTINEL_PREWARM_INTERVAL_S` | no | `300` | Seconds between sweeps of all streams. Must stay below the origin's rolling-window length or frames are missed permanently — radar-display keeps 7 frames at ~140 s (~16 min). |
| `SENTINEL_PREWARM_CONCURRENCY` | no | `3` | Simultaneous in-flight prewarm fetches, bounded independently of operator traffic. |
| `SENTINEL_BACKUP_HOST_PATH` | no | `sentinel_backups` | Host directory `ops/backup.sh` writes to, mounted read-only at `/data/backups` so `layer0.self.backup` can watch freshness. Set it to the same absolute path as the cron's `SENTINEL_BACKUP_DIR`; left unset the check reports "backup monitoring not configured" and stays silent. (`SENTINEL_BACKUP_PATH` on the deploy stack.) |
| `SENTINEL_RD_VERIFY_TLS` | no | `1` | TLS verification for radar-display, the origin serving per-elevation tilt imagery. Its certificate expired in 2026-05 and verification was disabled to keep imagery working; the certificate was renewed 2026-07-14, so verification is on again. Set `0` **only** if it lapses again and you need tilts back before it is fixed — `layer0.net.radardisplay_tls` will be failing while that is true. |

!!! warning "`SENTINEL_PREWARM_ENABLED` is the only setting that creates upstream load nobody asked for"
    Every other request Sentinel makes is a scheduled check or an operator
    looking at something. Prewarm is neither, so it ships off.

    Measured on the reference deployment (2026-09-05), enabling it takes the
    archive from **~4,000 images/day to ~49,000**, and disk from ~280 MB/day
    to **~1.1 GB/day** — about 34 GB/month, or 12 years on a 4.9 TB share. The
    request load is roughly 8/min against radarca and 33/min against
    radar-display.

    Both are someone else's production systems, and radarca is slow even when
    idle (p50 3.4 s, p90 8.3 s). Prewarm reuses the same LRU, archive and
    single-flight as operator traffic, so a stream it already holds costs
    nothing — steady-state cost is one fetch per genuinely new frame, not one
    per sweep. Watch `prewarm.fetched` vs `prewarm.already_had` in
    `/api/_debug/stats`: a sweep that is mostly `fetched` means the interval
    is too long for the origin's window and frames are being lost.

---

## Admin bootstrap

Read on first start when the `users` table is empty. **Ignored
afterwards.**

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SENTINEL_ADMIN_EMAIL` | first-start only | — | First admin's email. |
| `SENTINEL_ADMIN_PASSWORD` | first-start only | — | First admin's password. |
| `SENTINEL_ADMIN_DISPLAY_NAME` | no | — | Shown in the admin UI. |

---

## Public URL

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SENTINEL_PUBLIC_URL` | no | — | URL users actually visit. Embedded in alert emails. Blank = no "Open in dashboard" link **and no acknowledge link** in emails. |

This is **not** a listen address. It's purely the URL operators
see when an email lands.

!!! warning "Leaving it blank costs you the ack link"
    The per-recipient acknowledge link in alert emails is built from
    this value, so with it unset the emails still send but carry no way
    to acknowledge from the mail itself — the escalation rungs then run
    to completion unless someone opens the dashboard. If alerting is
    configured, set this.

---

## Radar echo check

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SENTINEL_NO_ECHO_ALERT_RADARS` | no | (blank = all on trial) | The X-bands whose `layer3.echo` check may alert, by id, separated by commas (e.g. `XSWR,XEBY`). The others only record what they would have said. See [Radar Echo Check](09-radar-no-echo.md). |

---

## Camera pictures

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SENTINEL_CAMERA_ARCHIVE_ENABLED` | no | `0` | `1` saves the pictures of the map's Caltrans cameras in the image archive, about 145 MB a day. The backend then asks Caltrans and the National Weather Service for something every few minutes. See [Camera Pictures](11-camera-pictures.md). |
| `SENTINEL_CAMERA_KEEP_DAYS` | no | `90` | Days that all the pictures are kept. Days with a flood alert are kept for good. |

---

## Server vitals

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SENTINEL_VITALS_SERVERS` | no | (blank = off) | The servers that may push their vitals, as `number:name:sha256-of-token`, separated by commas. The number is public, and the name is only shown to signed-in users. See [Server Vitals](10-server-vitals.md). |

---

## Radome monitoring

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SENTINEL_RADOME_URL` | no | (blank = off) | The https root of Radome, the data download site (e.g. `https://data.example.edu`). Set, it registers ten `layer0.radome.*` checks. Only the stack that monitors Radome sets it. |
| `SENTINEL_RADOME_TOKEN` | with the URL | (blank) | The status token Radome's admin site issues. Sentinel sends it as a bearer token on `GET /status`, and never on `/healthz`. |

`layer0.radome.reach` fetches the public `/healthz` and reads the certificate's expiry from its own TLS handshake, warning within 30 days, and a failed verification names its cause (e.g., an expired certificate). It depends on `layer0.net.dns`, so a failure of Sentinel's own resolver demotes it, while a lookup of Radome's name that fails on its own stays a failure.

`layer0.radome.status` fetches `/status` with the token and checks the document against the contract. A fetch must finish within 20 s, body included, and the body is read uncompressed up to 64 KiB. The check fails on an HTTP error, a refused token, a redirect (which it doesn't follow with the token), a compressed or oversize body, a document that breaks the contract, one that repeats the `generated_at` of any of the last 16 documents (a cached answer), or one whose `generated_at` is more than 5 min behind Sentinel's clock. It warns when Radome's clock runs more than 5 min ahead. A document at a `schema` major that Sentinel can't read yet is an error until a release that reads it ships. Unknown fields and extra components change no verdict and are listed in the payload. The `document_lag_s` metric records the gap between `generated_at` and Sentinel's clock, which is the measurement to check the 5-min bound against.

The eight component checks, one for each component Radome reports (e.g., `layer0.radome.storage`), judge the document the status check fetched and make no requests of their own. Radome's pass, warn, and fail carry over, and `unknown` warns. A component fails as stale when its age (from its `checked_at` to when Sentinel received the document, by Sentinel's clock) passes three of its own intervals, whatever it reports, and it fails when Radome dates the measurement more than 1 s after the document. A component check reports that verdict for up to 90 s after the document arrived, which means a passing row can rest on a reading up to three intervals plus 90 s old. Without a document that recent it skips without closing an open alarm.

The Radome checks are exempt from the scheduler's rule that reads DNS error words in a summary as a failure of Sentinel's resolver. A component's summary is Radome's own message, which can quote such words about Radome's faults, and the exemption keeps those failures paging.

A bad URL (not HTTPS, or with a user, query, or fragment) or a missing token doesn't stop the stack. The checks report it as an error on the dashboard instead.

---

## Ports (host-side mapping)

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `BACKEND_PORT` | no | `8000` | Host-side port mapped to the backend container. |
| `FRONTEND_PORT` | no | `3000` | Host-side port mapped to the frontend container. |

To bind to localhost only (recommended when a reverse proxy is in
front), edit `ops/docker-compose.ghcr.yml`'s `ports:` block:

```yaml
ports:
  - "127.0.0.1:${BACKEND_PORT:-8000}:8000"
```

---

## Frontend build args

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `PUBLIC_SENTINEL_API_BASE` | no | blank → resolve at runtime from `window.location.hostname:8000` | Bake a backend origin into the frontend image. Set when the frontend and backend live at different origins. |

This is consumed at **image build time** (frontend Dockerfile build
arg), not at container runtime. To change it on an existing image,
rebuild the frontend with `docker compose build frontend`.

---

## GHCR pull (compose-time)

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SENTINEL_TAG` | no | `latest` | Which image tag to pull from GHCR. Pin to `vX.Y.Z` for production. |

Used by `ops/docker-compose.ghcr.yml`. Has no effect with the
source-build compose (`docker-compose.prod.yml`).

---

## Database location overrides

If you're running Postgres **outside** the compose stack (managed
service, separate VM), the backend connects via `SENTINEL_DB_URL`
only — the `POSTGRES_*` vars are unused. Set:

```bash
SENTINEL_DB_URL=postgresql://user:pass@external-host:5432/sentinel
```

The backend's `Store.connect()` applies `schema.sql` on every
start, so an empty external database will be initialized
automatically.

---

## Diagnostic / debug flags

These don't normally need to be set — included for completeness.

| Variable | Default | Purpose |
|---|---|---|
| `SENTINEL_TLS_DAYS_FLOOR` | `30` | Warn when TLS cert has less than this many days left. |
| `SENTINEL_HTTPX_TIMEOUT_S` | `12` | Total timeout for outbound HTTP probes. |

---

### `SENTINEL_RECENTFILES_DIR`

> **Renamed in v0.8.3** from `SENTINEL_RECENTFILES_ROOT`, which is no longer
> read. The meaning inverted with the name: v0.8.2 appended
> `PRODUCTS/Radar_processed/recentfiles` to it, so the *same value* is correct
> on v0.8.2 and wrong here. A stale config therefore fails as **unset** — the
> checks do not register, and the backend logs the rename at startup — rather
> than resolving to a wrong path and producing nine plausible failures whose
> real cause is the image tag.

Container path naming the composite's input staging directory **itself** — the
check appends only the per-radar directory name. On the AQPI deployment the host side is
the secondary archive's tree, **not** the main archive tree `SENTINEL_BACKEND_ROOT` points at, so it
needs its own read-only bind mount:

```bash
SENTINEL_RECENTFILES_HOST_PATH=the QPE staging root/PRODUCTS/Radar_processed/recentfiles
SENTINEL_RECENTFILES_DIR=/recentfiles
```

In v0.8.2 the code appended `PRODUCTS/Radar_processed/recentfiles` itself, so
this had to point two levels *above* `recentfiles` — a variable called
`RECENTFILES_ROOT` that must not name `recentfiles`. It was duly set from the
name rather than from the code, producing
`/recentfiles/PRODUCTS/Radar_processed/recentfiles/KBBX` on all nine rows.
Mounting the subtree directly is also a narrower exposure than the whole
project. If it is set too shallow, the check now says so by name rather than
reporting a missing mount.

Unset, the nine `layer3.input.*` checks do not register. That is the intended
behaviour and not a degradation: v0.8.0 resolved this path relative to
`SENTINEL_BACKEND_ROOT`, which on the AQPI deployment contains a copy of the tree
abandoned in March 2026 — right directory names, right filename conventions,
20 files each, 202 days stale — and reported eight radars healthy against it.
A guessed path is worse than an absent check, which is why this one has no
default and no fallback. Same reasoning as `SENTINEL_SSCB_ROOT`: a tree on a
different share gets its own setting.

### `SENTINEL_TILT_ROOT`

> **New in v0.15.0.**

Where radar-display's document root is mounted, as a CONTAINER path. Pair it
with `SENTINEL_TILT_HOST_PATH`, the host path to bind-mount there.

`radardisplay.engr.colostate.edu` serves that root verbatim: the URL path
`/<RADAR>/images/el_<n>/<moment>_<frame>.png` is the path on disk under it,
and `json/el_<n>/radar_plot_<n>.json` sits beside each frame. Two frames
fetched over HTTP on 2026-11-21 matched the files byte for byte. So
`/api/upstream/tilt_steps` and `/api/upstream/tilt_image.png` read files
where a tree resolves, and fall back to HTTP where none does.

```bash
SENTINEL_TILT_HOST_PATH=`backend_root`/htdocs
SENTINEL_TILT_ROOT=/tilt
```

**Leave both unset on AQPI.** That tree is `htdocs/` inside the main archive mount
`SENTINEL_BACKEND_ROOT` already names, so the path derives from `TILT_TREE`
under it and setting these would give one directory a second name.

Set them where the tilts are on a share the deployment does not already
mount. XQPI is that case: FLOW's per-elevation frames sit beside the five
AQPI radars under the AQPI root on the main archive, and an XQPI stack mounts only
the secondary archive, so a path derived from its own `SENTINEL_BACKEND_ROOT` would name a
directory that does not exist. Unset there leaves the tilt routes on HTTP,
which for XQPI means no tilts at all, since nothing serves FLOW over HTTP.

A profile declares whether it has a derivable tree at all through
`TILT_TREE`, which is `"htdocs"` on AQPI and empty on XQPI. Empty resolves to
no tree rather than to a plausible-looking wrong one, for the same reason
`SENTINEL_RECENTFILES_DIR` above has no default.

## What's NOT an env var

Some configuration deliberately lives in code or DB, not env:

- **Detection thresholds** — at `settings.thresholds` (jsonb), edited
  via `/admin/thresholds`. Override `config.py` defaults are the only
  knob, not env-var-controlled.
- **Routing rules + recipients** — at `settings.alerts_config` (jsonb)
  or `alerts.yaml`, edited via `/admin/alerts`.
- **SMTP credentials** — at `settings.smtp` (jsonb), edited via
  `/admin/email`. (Or `alerts.yaml`'s `smtp:` block as fallback.)
- **VAPID keys** — auto-generated at `settings.vapid_keys`.
- **Group definitions** — `groups` + `group_members` tables.
- **Daily-report content** — at `settings.digest` (jsonb), edited via
  `/admin/digest`: recipients, schedule, and which signal each radar
  and product is reported from.
- **Per-tier alarm gate** — at `settings.alarm_tiers` (jsonb), edited
  on the same page. Its own key, not part of `settings.digest`, so
  that turning the morning email off cannot change who gets paged.

The pattern: anything an operator might change after deploy lives
in the database with an admin UI. Env vars are reserved for
deploy-time concerns (where to listen, where the DB is, what URL
to embed in emails).
