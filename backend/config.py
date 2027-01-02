"""Runtime settings + upstream-system knowledge.

Loaded from environment with `.env` interpolation. The ``SETTINGS`` instance
is created lazily on first import (read once). All defaults match
.env.example so a forgotten env var doesn't crash the app — only the DB URL
is required.
"""
from __future__ import annotations
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from dotenv import load_dotenv

from .vitals.servers import parse_servers

# Auto-load .env from the project root (one level above backend/). Idempotent
# and safe to call multiple times. main.py also calls load_dotenv() — this
# call is a backstop for tooling/tests that import config directly.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    db_url: str
    base: str                # upstream system under monitoring
    data_dir: Path
    api_host: str
    api_port: int
    log_level: str
    archive_enabled: bool
    archive_root: Path
    archive_retention_days: int | None    # None == permanent
    cold_root: Path                       # offloaded CSV exports land here
    # A file that must exist at the root of the archive and cold stores before
    # anything is written there, or None for no such test. See storage_io.py.
    storage_marker: str | None
    db_retention_days: int | None         # None == keep all rows in the hot DB
    retention_hour_utc: int               # daily sweep runs at this UTC hour
    admin_email: str                       # bootstrap admin (only used if no users exist)
    admin_password: str
    admin_display_name: str
    public_url: str                        # dashboard URL embedded in alert emails (empty = omit)
    prewarm_enabled: bool                  # background capture of every moment + tilt
    prewarm_interval_s: int                # seconds between sweeps of all streams
    prewarm_concurrency: int               # simultaneous in-flight prewarm fetches
    # Backend (filesystem) monitoring, stages LB1/LB2. None == disabled, and those
    # checks are then never registered. The test deployment has no VPN and mounts
    # neither the main archive nor the secondary archive, so it leaves both unset and runs an identical image with
    # no new checks at all. These are CONTAINER paths, not host paths.
    profile: str                           # "aqpi" (default) or "xqpi" — see backend/profiles
    backend_root: Path | None              # the main archive web-files root, read-only bind mount
    sscb_root: Path | None                 # C-band tree on the secondary archive, read-only
    # radar-display's document root, when this deployment mounts it. Its own
    # setting rather than a subpath of backend_root, because the tree lives on
    # the main archive under the AQPI web-files root while XQPI mounts only the secondary archive, so one
    # derived path would be right for one profile and a decoy for the other.
    # Unset falls back to TILT_TREE under backend_root, which is correct on
    # AQPI, and to HTTP when neither resolves.
    tilt_root: Path | None
    # The composite's INPUT staging DIRECTORY — the `recentfiles` directory
    # itself, with only a per-radar name appended. Its own setting, with NO
    # default and no fallback, because it is not under backend_root and
    # assuming it was produced a silent decoy. See COMPOSITE_INPUT_HOST_SUBPATH.
    recentfiles_dir: Path | None
    # Radome, the data download site, monitored through its /healthz and
    # /status (wiki plans/118-). Empty means the layer0.radome.* checks don't
    # register. Only the stack that monitors Radome sets these. The URL is
    # checked when the checks run, so a typo shows on the dashboard instead
    # of stopping the stack.
    radome_url: str = ""
    radome_token: str = field(default="", repr=False)
    # The X-bands whose layer3.echo check may alert. The rest are on trial.
    no_echo_alert_radars: frozenset[str] = frozenset()
    # Whether products and radars are also read from radarca. HAS_RADARCA is
    # the answer for a deployment, since a profile may have no radarca at all.
    radarca_enabled: bool = True
    # Whether the map's Caltrans pictures are saved in the image archive, and
    # for how many days all of them are kept. Off by default, because it asks
    # two public services for something every few minutes.
    camera_archive_enabled: bool = False
    camera_keep_days: int = 90


def _switch(var: str, *, default: bool) -> bool:
    """Read an on/off environment variable.

    Args:
        var: The environment variable.
        default: The value when it is unset or empty.

    Returns:
        True for 1, true, yes, or on, and False for 0, false, no, or off.

    Raises:
        ValueError: For any other value, so a typo can't pass for a choice.
    """
    v = os.environ.get(var, "").strip().lower()
    if not v:
        return default
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{var} must be 1 or 0, got {v!r}")


def _camera_keep_days() -> int:
    """Read for how many days all camera pictures are kept.

    Returns:
        The days, 90 when unset. For anything but a whole number 0, which the camera archive
        refuses to start with. A typo then stops the saving and not the backend.
    """
    var = "SENTINEL_CAMERA_KEEP_DAYS"
    value = os.environ.get(var, "").strip() or "90"
    if value.isascii() and value.isdigit():
        return int(value)
    logging.getLogger(__name__).error("%s must be a whole number, got %r", var, value)
    return 0


def _opt_path(var: str) -> Path | None:
    """Optional filesystem root. Empty or unset -> None, so callers can test truthiness
    without worrying about the empty-string case."""
    v = os.environ.get(var, "").strip()
    return Path(v) if v else None


def _opt_marker(var: str) -> str | None:
    """Read an optional marker file name.

    Args:
        var: The environment variable.

    Returns:
        The name, or None when unset or empty.

    Raises:
        ValueError: For a name with a slash in it, or "." or "..", which would
            name a folder or a file outside the store's root.
    """
    v = os.environ.get(var, "").strip()
    if not v:
        return None
    if "/" in v or v in (".", ".."):
        raise ValueError(f"{var} must be a plain file name, got {v!r}")
    return v


# === Renamed in v0.8.3, and NOT read under the old name on purpose ===
#
# It was SENTINEL_RECENTFILES_ROOT, and in v0.8.2 the code appended
# PRODUCTS/Radar_processed/recentfiles to it — so the variable had to point two
# levels ABOVE recentfiles. v0.8.3 drops that join, which inverts what the same
# value means.
#
# Reading the old name would therefore silently REINTERPRET a correct v0.8.2
# config as a wrong one: `the QPE staging root` resolves to
# `/recentfiles/KBBX`, and the deployment gets nine plausible "staging
# directory does not exist" rows whose cause is the image tag. A value that is
# right or wrong depending on which version is running is a worse trap than the
# original name, which was at least wrong consistently.
#
# So the old name is not read. A stale config fails as UNSET — the nine checks
# do not register, which is the designed safe outcome — and this says so at
# startup rather than leaving someone to wonder where the rows went. Not fatal:
# the whole monitoring stack refusing to boot over one optional check group
# would be a worse outcome than the group being absent.
def _warn_renamed_recentfiles() -> None:
    import logging
    if os.environ.get("SENTINEL_RECENTFILES_ROOT", "").strip() and not \
            os.environ.get("SENTINEL_RECENTFILES_DIR", "").strip():
        logging.getLogger(__name__).error(
            "SENTINEL_RECENTFILES_ROOT is set but is no longer read: it was "
            "renamed to SENTINEL_RECENTFILES_DIR in v0.8.3, and its MEANING "
            "changed with it. It must now name the `recentfiles` directory "
            "ITSELF (container path, e.g. /recentfiles), not the project root "
            "above it, and the host mount should point at "
            "<project>/%s. Until it is set, the layer3.input.* checks do not "
            "register.", "PRODUCTS/Radar_processed/recentfiles")


def _load() -> Settings:
    db = os.environ.get("SENTINEL_DB_URL")
    if not db:
        raise RuntimeError(
            "SENTINEL_DB_URL is not set. Copy .env.example to .env or export "
            "it before launching."
        )
    data_dir = Path(os.environ.get("SENTINEL_DATA_DIR", "./data")).resolve()
    retention_env = os.environ.get("SENTINEL_ARCHIVE_RETENTION_DAYS", "").strip()
    retention = int(retention_env) if retention_env else None
    db_retention_env = os.environ.get("SENTINEL_DB_RETENTION_DAYS", "").strip()
    db_retention = int(db_retention_env) if db_retention_env else None
    return Settings(
        db_url=db,
        base=os.environ.get("SENTINEL_BASE", "https://radarca.engr.colostate.edu"),
        profile=os.environ.get("SENTINEL_PROFILE", "aqpi").strip().lower() or "aqpi",
        backend_root=_opt_path("SENTINEL_BACKEND_ROOT"),
        sscb_root=_opt_path("SENTINEL_SSCB_ROOT"),
        tilt_root=_opt_path("SENTINEL_TILT_ROOT"),
            recentfiles_dir=_opt_path("SENTINEL_RECENTFILES_DIR"),
        data_dir=data_dir,
        api_host=os.environ.get("SENTINEL_API_HOST", "127.0.0.1"),
        api_port=int(os.environ.get("SENTINEL_API_PORT", "8000")),
        log_level=os.environ.get("SENTINEL_LOG_LEVEL", "INFO"),
        # Prewarm is OFF by default. It is the only thing in Sentinel that
        # generates upstream traffic no operator asked for, and the increase is
        # not marginal: measured on the reference deployment it takes the
        # archive from ~4k images/day to ~49k, and adds sustained request load
        # against two origins (one of which, radarca, is someone else's slow
        # production research system). That is a decision for whoever runs the
        # instance, not a default they inherit.
        prewarm_enabled=os.environ.get("SENTINEL_PREWARM_ENABLED", "0") in ("1", "true", "yes"),
        # One sweep visits every stream once. 300 s keeps tilts complete: their
        # rolling window is 7 frames x ~140 s (~16 min), so a sweep every 5
        # minutes cannot miss a frame even if one sweep is skipped entirely.
        prewarm_interval_s=int(os.environ.get("SENTINEL_PREWARM_INTERVAL_S", "300")),
        prewarm_concurrency=int(os.environ.get("SENTINEL_PREWARM_CONCURRENCY", "3")),
        archive_enabled=os.environ.get("SENTINEL_ARCHIVE_ENABLED", "1") not in ("0", "false", "no"),
        archive_root=Path(os.environ.get("SENTINEL_ARCHIVE_ROOT", str(data_dir / "archive"))).resolve(),
        archive_retention_days=retention,
        cold_root=Path(os.environ.get("SENTINEL_COLD_ROOT", str(data_dir / "cold"))).resolve(),
        storage_marker=_opt_marker("SENTINEL_STORAGE_MARKER"),
        db_retention_days=db_retention,
        retention_hour_utc=int(os.environ.get("SENTINEL_RETENTION_HOUR_UTC", "9")),
        admin_email=os.environ.get("SENTINEL_ADMIN_EMAIL", ""),
        admin_password=os.environ.get("SENTINEL_ADMIN_PASSWORD", ""),
        admin_display_name=os.environ.get("SENTINEL_ADMIN_DISPLAY_NAME", ""),
        public_url=os.environ.get("SENTINEL_PUBLIC_URL", "").rstrip("/"),
        radome_url=os.environ.get("SENTINEL_RADOME_URL", "").strip(),
        radome_token=os.environ.get("SENTINEL_RADOME_TOKEN", "").strip(),
        no_echo_alert_radars=frozenset(
            os.environ.get("SENTINEL_NO_ECHO_ALERT_RADARS", "").upper().replace(",", " ").split()
        ),
        radarca_enabled=_switch("SENTINEL_RADARCA_ENABLED", default=True),
        camera_archive_enabled=_switch("SENTINEL_CAMERA_ARCHIVE_ENABLED", default=False),
        camera_keep_days=_camera_keep_days(),
    )


SETTINGS = _load()
_warn_renamed_recentfiles()


# --------------------------------------------------------------------------
# Upstream knowledge (radarca.engr.colostate.edu — from the characterization).
# Mirrors validation_tests/config.py but lives here so backend code doesn't
# depend on the validation tree.
# --------------------------------------------------------------------------

# Display label to the suffix the published tree uses, in
# details_<suffix>.json and images/<suffix>/. Read off the mount on
# 2026-11-21.
#
# PRODUCT_UNIT_STATE below records which of these the deployment keeps
# current, because three of them it does not, and an old subtree's frames
# look exactly like this hour's.
UNITS_DEPTH = {"in": "in", "mm": "mm"}
UNITS_RATE = {"in/h": "in", "mm/h": "mm"}

# Where each product's units come from, last read on 2026-12-28.
#
# "live" is a subtree that is being written. "converted:<unit>" is a unit the
# console shows by requesting the named unit's frames and converting the
# numbers. "stale:YYYY-MM-DD" is a subtree that stopped on that date, which
# the picker still offers with a warning.
#
# The radar rain products are converted because their millimeter frames were
# dropped on purpose on 2026-09-30 and won't be restored. The old ones are
# still on disk, and a request that names "mm" still gets them.
PRODUCT_UNIT_STATE: dict[str, dict[str, str]] = {
    "qpe_15min":              {"in": "live", "mm": "converted:in"},
    "qpe_1hr":                {"in": "live", "mm": "converted:in"},
    "precip_rate_radar":      {"in/h": "live", "mm/h": "converted:in/h"},
    "fcst_total_precip":      {"in": "live", "mm": "live"},
    "fcst_total_precip_cum":  {"in": "live", "mm": "live"},
    "fcst_precip_rate":       {"in/h": "live", "mm/h": "live"},
}


# Per-product expectations.
PRODUCTS = {
    "qpe_15min":              {"details": "rain15min/details_in.json",
                               "image_dir": "rain15min/images/",
                               "cadence_s": 120, "expected_steps": 31,
                               "max_freshness_s": 360, "min_png_bytes": 5_000,
                               "unit": "in", "unit_subdir": True,
                               "units": UNITS_DEPTH},
    "qpe_1hr":                {"details": "rain60min/details_in.json",
                               "image_dir": "rain60min/images/",
                               "cadence_s": 120, "expected_steps": 31,
                               "max_freshness_s": 360, "min_png_bytes": 5_000,
                               "unit": "in", "unit_subdir": True,
                               "units": UNITS_DEPTH},
    "precip_rate_radar":      {"details": "rainrate/details_in.json",
                               "image_dir": "rainrate/images/",
                               "cadence_s": 120, "expected_steps": 31,
                               "max_freshness_s": 360, "min_png_bytes": 5_000,
                               "unit": "in/h", "unit_subdir": True,
                               "units": UNITS_RATE},
    "comp_ref":               {"details": "composite_ref_max/details.json",
                               "image_dir": "composite_ref_max/images/",
                               "cadence_s": 120, "expected_steps": 31,
                               "max_freshness_s": 360, "min_png_bytes": 5_000,
                               "unit": "dBZ"},
    # max_freshness_s was -3000, which is exactly where a healthy cycle ends,
    # so the threshold had approximately zero slack against the publish
    # interval and a single late cycle failed the check.
    #
    # Measured over 7 days to 2026-09-15, with the 2026-09-14 01:26-15:32
    # stall excluded so the tail is churn and not one real outage
    # (n=9,200 samples of age_s):
    #
    #     p50 -3227   p90 -3078   p99 -2750   p99.5 -2122   p99.9 -11
    #
    # A cycle publishes at age ~-3360 and drifts to ~-3000 over about six
    # minutes, then republishes. One missed publish therefore lands near
    # -2640 and two near -2280, so -2400 tolerates exactly one missed cycle
    # and catches the second. Share of samples failing: 1.99% at -3000,
    # 0.62% at -2400 — the removed two-thirds are single-cycle lateness,
    # which produced six pass/fail flips in the 00:00-01:00 UTC hour on
    # 2026-09-14 alone. That churn is the reason the real stall an hour
    # later was bulk-acknowledged at 04:00 and then ran for another eleven
    # hours unnoticed; a threshold that cries wolf is a threshold that gets
    # acked reflexively.
    #
    # Detection of a genuine stall is ~10 minutes later than before, which
    # is the whole cost, against a stall that lasted 14h 06m.
    #
    # `rewritten`: each run writes its whole window again under the same
    # valid-time names (seen on the published tree, 2027-01-01), so a name
    # holds a different forecast every run. Keyed on the name, the map served
    # an older run's forecast.
    "comp_now":               {"details": "composite_nowcast/details.json",
                               "image_dir": "composite_nowcast/images/",
                               "cadence_s": 120, "expected_steps": 31,
                               "max_freshness_s": -2400, "min_png_bytes": 5_000,
                               "unit": "dBZ", "rewritten": True},
    # Forecast products: two non-obvious calibrations.
    # 1. `min_png_bytes` lowered to 1500 — these products legitimately
    #    produce sub-5KB PNGs when no precip is predicted (most of a clear
    #    day). 1500 catches a truly-corrupt zero-byte response without
    #    flagging the clear-sky case.
    # 2. `expected_steps: None` disables E_step_count entirely — the
    #    upstream model adjusts its forecast horizon hour-to-hour
    #    (observed range: 19-130 steps in a single week for fcst_temp).
    #    No fixed tolerance makes sense; the check is skipped per-row.
    # `step_named`: the frames are named by step (C_hrrr_prate_step41.png),
    # and every model run overwrites the same names. The file name alone
    # therefore never identifies the bytes, and the image proxy keys these
    # frames on name and valid time (see upstream._frame_key). Keyed on the
    # name, the map served each step's first capture for weeks.
    "fcst_total_precip":      {"details": "total_precip/details_in.json",
                               "image_dir": "total_precip/images/",
                               "cadence_s": 3600, "expected_steps": None,
                               "max_freshness_s": 7200, "min_png_bytes": 1_500,
                               "unit": "in", "unit_subdir": True,
                               "units": UNITS_DEPTH, "step_named": True},
    "fcst_total_precip_cum":  {"details": "total_precip_cumulative/details_in.json",
                               "image_dir": "total_precip_cumulative/images/",
                               "cadence_s": 3600, "expected_steps": None,
                               "max_freshness_s": 7200, "min_png_bytes": 1_500,
                               "unit": "in", "unit_subdir": True,
                               "units": UNITS_DEPTH, "step_named": True},
    "fcst_precip_rate":       {"details": "precip_rate/details_in.json",
                               "image_dir": "precip_rate/images/",
                               "cadence_s": 900, "expected_steps": None,
                               "max_freshness_s": 7200, "min_png_bytes": 1_500,
                               "unit": "in/h", "unit_subdir": True,
                               "units": UNITS_RATE, "step_named": True},
    "fcst_temp":              {"details": "temperature/details_F.json",
                               "image_dir": "temperature/images/",
                               "cadence_s": 3600, "expected_steps": None,
                               "max_freshness_s": 7200, "min_png_bytes": 5_000,
                               "unit": "F", "unit_subdir": True, "step_named": True},
    # The four CoSMoS products are published in meters. radarca's catalog
    # advertises them as feet and this table copied that, while the
    # colorbars the publisher draws beside the frames are labelled m and
    # run 0 to 5 for depth and -4 to 10 for level. Meters confirmed for
    # depth on 2026-11-21, and level the same day from the plotting
    # scripts themselves: waterLevel declares units='meters' in the
    # CoSMoS netCDF and none of the four plotters applies a conversion,
    # with no occurrence of 3.28, 0.3048, ft or feet in any of them. The
    # _ft filenames are stale and the catalog is wrong on all four.
    # A readout off by 3.28 is worse than none, so the ramp and this
    # label are kept on one source.
    "water_level":            {"details": "water_level/details.json",
                               "image_dir": "water_level/images/",
                               "cadence_s": 3600, "expected_steps": 19,
                               "max_freshness_s": -3600, "min_png_bytes": 5_000,
                               "unit": "m", "rewritten": True},
    "water_depth":            {"details": "water_depth/details.json",
                               "image_dir": "water_depth/images/",
                               "cadence_s": 3600, "expected_steps": 19,
                               "max_freshness_s": -3600, "min_png_bytes": 5_000,
                               "unit": "m", "rewritten": True},
    "max_water_level":        {"details": "max_water_level/details.json",
                               "image_dir": "max_water_level/images/",
                               "cadence_s": None, "expected_steps": 1,
                               "max_freshness_s": 90_000, "min_png_bytes": 5_000,
                               "unit": "m", "rewritten": True},
    "max_water_depth":        {"details": "max_water_depth/details.json",
                               "image_dir": "max_water_depth/images/",
                               "cadence_s": None, "expected_steps": 1,
                               "max_freshness_s": 90_000, "min_png_bytes": 5_000,
                               "unit": "m", "rewritten": True},
}

# Radar id → on-disk folder slug (from the JS bundle's `C` map).
RADAR_FOLDER = {
    "XEBY":  "ebay",
    "XSCV":  "scvw",
    "XSCW":  "scwa",
    "XSCR":  "scrz",
    "XSWR":  "swyr",
    "CBAND": "sscb",
}
# Radar-status API uses these aliases for the same radars.
STATUS_TO_RADAR = {"EBAY": "XEBY", "CBand": "CBAND"}

# Per-radar GHOST_UP detection threshold: max wall-clock seconds since the
# newest image filename's timestamp before we treat the radar as silent.
#
# !!! A THRESHOLD IS ONLY VALID FOR THE BASIS IT WAS FITTED TO !!!
#
# These are fitted to the FILENAME (declared) basis — see "newest image
# filename's timestamp" above. LB2 reads them through
# thresholds.get_radar(rid, "backend_silent_s", <value from here>), so a
# STORED override replaces them entirely and carries no record of which basis
# it was fitted under. Nothing in the system connects the two.
#
# That cost us an outage on 2026-10-05. LB2_FRESHNESS is a single GLOBAL flag,
# so moving the five X-bands from dir_mtime to the declared basis moved CBAND
# too — and CBAND is the one radar with a multi-minute publish lag (mtime minus
# declared: p50 240 s, p90 316 s), invisible under dir_mtime and fully counted
# under declared time. Its stored backend_silent_s of 300 s had been tightened
# to be meaningful against directory mtimes, where the age read 97-155 s. Under
# the new basis the same 300 s is breached 71.9% of the day, and CBAND went
# from 2.6% non-pass to 91% non-pass across the deploy with the limit
# unchanged. The stored value was already marginal beforehand (10 warns in 389
# runs), so it was a tight value pushed over rather than a good one broken.
#
# Before changing LB1_FRESHNESS or LB2_FRESHNESS, re-derive every affected
# radar's limit against the NEW basis, including the ones the change was not
# "about" — the flag is global even when the intent is not. Measure the
# publish lag, not just the cadence: lag p90 + inter-arrival p90 is the floor.
# Values are ~1.5× each radar's observed worst-case gap, with a 4-min floor
# (no point firing on a single missed scan when the cadence is tight).
#
# Methodology: sample /api/xbandRadarImages/ for each radar, take the max
# observed inter-scan gap over the rolling ~1 h window, round up to the
# nearest minute. Re-tune periodically; cadences drift.
#
# Last calibrated 2026-05-17 — see PR audit, gap distributions were:
#   XEBY  median 180s, max 180s  → 300s   (very regular 3-min cadence)
#   XSCW  median 120s, max 480s  → 720s   (mostly 2-min, occasional 8-min)
#   XSCR  median 120s, max 180s  → 300s   (mostly 2-min, occasional 3-min)
#   XSWR  median 120s, max 120s  → 240s   (perfect 2-min cadence)
#   CBAND median 240s, max 300s  → 600s   (variable; bumped from 480s
#                                            after operator-observed
#                                            bouncing — 10 min is more
#                                            comfortable for this radar)
#   XSCV  (down at calibration)  → 600s   (X-band default)
#
# Default for any radar not listed: 600s.
# Recalibrated 2026-08-26. THE CHECK GATES ON PUBLISHED-IMAGE AGE, NOT SCAN
# CADENCE — that distinction is the whole reason these values changed.
#
# `age = now - newest_published_timestamp` includes upstream's PUBLICATION
# LAG, which on this fleet runs ~300-500s. The May values were derived from
# inter-scan gaps (~120s) and so were impossible to satisfy: XSWR scans every
# 120s and delivers ~27 images per poll, yet reported GHOST_UP on 96% of runs
# in the 24h to 2026-08-26 because its 240s threshold sat below the
# publication lag alone.
#
# Basis: 1.5 x the observed p99 of the `primary_age_s` metric over 24h of
# healthy operation, cross-checked against `python -m backend.tune_silent_fail`
# (which now accounts for lag) and rounded up to the minute. Where the two
# disagreed the more conservative — larger — value was taken, because a
# too-tight threshold produces constant false GHOST_UP while a slightly loose
# one only delays detection of a frozen feed.
#
#   radar   age_p99(24h)   tool rec   chosen    was
#   XSCV       425 s         600      660       600
#   XSCW       478 s         540      720       720   (tool's 540 < observed max 596)
#   XSCR       n/a*          780      780       300
#   XSWR       429 s         600      660       240
#   CBAND      717 s         780     1080       600   (tool's 780 < 1.5 x p99)
#   XEBY       no scans       —       300       300   (declared DOWN upstream)
#
#   * XSCR's age percentiles are contaminated by genuine outages (only 79 of
#     582 runs had any images), so the tool's lag-based figure is used.
#
# SAFETY: raising these cannot hide an outage. A radar publishing NO images is
# marked not-fresh regardless of threshold (`elif primary_n == 0` in
# layer2_radar), and 5,042 of XSWR's 7,950 GHOST_UPs over 14 days were exactly
# that. Thresholds only govern the "images present but stale" (frozen feed)
# case, where the cost is detection latency: XSWR 240s -> 660s, i.e. a frozen
# feed is caught in 11 minutes instead of 4.
#
# Re-tune monthly with `python -m backend.tune_silent_fail`.
RADAR_SILENT_FAIL_S = {
    "XEBY":  300,
    "XSCV":  660,
    "XSCW":  720,
    "XSCR":  780,
    "XSWR":  660,
    "CBAND": 1080,
}

# Moment name → productPrefix mapping (the JS bundle's `j` object + L's CBAND
# exception).
MOMENT_TO_PREFIX_DEFAULT = {
    "Reflectivity":              "CorrReflectivity",
    "Differential Reflectivity": "CorrDifferentialReflectivity",
    "Velocity":                  "Velocity",
    "PhiDP":                     "FilteredPhiDP",
    "RhoHV":                     "RhoHV",
}


def moment_to_prefix(radar_id: str, moment: str) -> str:
    """The filename prefix one radar publishes a moment under.

    Args:
        radar_id: Radar id, from RADAR_FOLDER or NEXRAD_SITES.
        moment: Moment name in this profile's vocabulary.

    Returns:
        The prefix.

    Raises:
        KeyError: If this radar does not publish the moment.
    """
    if radar_id in NEXRAD_SITES:
        return NEXRAD_MOMENT_PREFIX[moment]
    if radar_id == "CBAND" and moment == "PhiDP":
        return "PhiDP"
    return MOMENT_TO_PREFIX_DEFAULT[moment]


X_MOMENTS = list(MOMENT_TO_PREFIX_DEFAULT.keys())


def moment_prefix_table() -> dict[str, dict[str, str]]:
    """Every radar's moments and the prefixes they publish under.

    This is the `moment_prefixes` field of /api/version. The X-band and
    C-band radars list every X_MOMENTS label. The NEXRAD sites list only
    what their plotter draws, so the map leaves them off for the rest.

    Returns:
        Radar id to {moment label: published prefix}.
    """
    table = {rid: {m: moment_to_prefix(rid, m) for m in X_MOMENTS}
             for rid in RADAR_FOLDER}
    table.update({rid: dict(NEXRAD_MOMENT_PREFIX) for rid in NEXRAD_SITES})
    return table


# Temperature uses "F" or "Deg" (note: NOT "DEG") for its subdir.
TEMP_UNIT_SUBDIR = {"F": "F", "DEG": "Deg"}

def _product_cfg(product_id: str) -> dict[str, object]:
    """One product's config entry, typed.

    PRODUCTS is a literal whose values mypy widens to `object`, and the
    profiles reassign it wholesale, so annotating it there would ripple
    through every profile. The cast is confined to this one accessor
    instead.

    Args:
        product_id: The product.

    Returns:
        Its config entry.

    Raises:
        KeyError: If the product is not published by this profile.
    """
    return cast("dict[str, object]", PRODUCTS[product_id])


def _units_of(product_id: str) -> dict[str, str]:
    """A product's unit table, narrowed from the config's loose value type.

    Args:
        product_id: The product.

    Returns:
        Display label to on-disk suffix, empty for a one-unit product.

    Raises:
        KeyError: If the product is not published by this profile.
    """
    raw = _product_cfg(product_id).get("units")
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items()}


def product_units(product_id: str) -> list[str]:
    """The unit labels a product can be asked for, canonical first.

    Empty for a product published in one unit, which is most of them, and
    for temperature. Temperature writes a "Deg" subtree beside its "F" one,
    and all twelve of its frames were byte-identical to the "F" frames on
    2026-11-21, so a toggle there would move nothing while implying it had.

    Args:
        product_id: The product.

    Returns:
        The labels, with the canonical one first, or an empty list.

    Raises:
        KeyError: If the product is not published by this profile.
    """
    units = _units_of(product_id)
    if not units:
        return []
    canonical = str(_product_cfg(product_id)["unit"])
    rest = [u for u in units if u != canonical]
    return [canonical, *rest] if canonical in units else list(units)


def unit_suffix(product_id: str, unit: str | None) -> str:
    """The on-disk suffix for one of a product's units.

    Args:
        product_id: The product.
        unit: The label, or None for the product's canonical unit.

    Returns:
        The suffix used in details_<suffix>.json and images/<suffix>/.

    Raises:
        KeyError: If the product is not published by this profile.
        ValueError: If the product has no units, or does not have this one.
    """
    units = _units_of(product_id)
    if not units:
        raise ValueError(f"{product_id} is published in one unit only")
    want = str(_product_cfg(product_id)["unit"]) if unit is None else unit
    if want not in units:
        raise ValueError(
            f"{product_id} has no unit {want!r}; it has "
            f"{', '.join(sorted(units))}")
    return units[want]


def manifest_rel(product_id: str, unit: str | None = None) -> str:
    """The product's manifest path, relative to the published root.

    Args:
        product_id: The product.
        unit: Which unit's manifest, or None for the canonical one.

    Returns:
        A relative path.

    Raises:
        KeyError: If the product is not published by this profile.
        ValueError: If the product does not have this unit.
    """
    details = str(_product_cfg(product_id)["details"])
    if unit is None or not _units_of(product_id):
        if unit is not None:
            # Asking for a unit a one-unit product does not have is a
            # caller bug, not something to answer with the canonical file.
            _ = unit_suffix(product_id, unit)
        return details
    suffix = unit_suffix(product_id, unit)
    canonical = unit_suffix(product_id, None)
    return details.replace(f"details_{canonical}.json",
                           f"details_{suffix}.json")


# --------------------------------------------------------------------------
# Layer 4 image-QC profiles — per-product knobs for the heuristics.
#
# Why this exists: the default thresholds were tuned for radar imagery,
# where a saturated frame or a frame identical to the previous one is a
# real anomaly. Several forecast/model products instead encode scalar
# fields (water depth, accumulated precip, temperature) with thresholded
# color ramps that legitimately cluster pixels at color endpoints, and
# update on a much slower cadence than our 120s poll — so the default
# verdicts fire on normal operation. Override here per product.
# --------------------------------------------------------------------------
DEFAULT_L4_PROFILE: dict[str, object] = {
    "extreme_threshold": 0.40,
    # FROZEN means the pHash matches the previous run exactly. We always
    # suppress it on a low-coverage frame (a radar staring at clutter on a
    # quiet day is going to produce identical frames — that's not a stuck
    # feed, it's a calm world). `skip_frozen=True` suppresses FROZEN even
    # when coverage is high: appropriate for forecast products whose
    # cadence is slower than the L4 check cadence.
    "skip_frozen":         False,
    # Coverage floor (percent of pixels with data) below which FROZEN
    # always demotes to QUIET regardless of profile.
    "frozen_min_cov_pct":  5.0,
    # Skip the polar range-ring artifact detector. Set True for radars
    # whose image geometry doesn't match the X-band assumptions the
    # detector was tuned against (CBAND's 1800×1800 vs X-band's
    # ~700×700, plus different field-of-view + physics). All other Tier
    # 1 + Tier 2 stats are scale-invariant and apply cleanly.
    "skip_range_ring":     False,
}

L4_PROFILES: dict[str, dict[str, object]] = {
    # Hydrology forecasts — thresholded color ramps, hourly cadence.
    "water_depth":     {"extreme_threshold": 0.85, "skip_frozen": True},
    "max_water_depth": {"extreme_threshold": 0.85, "skip_frozen": True},
    "water_level":     {"extreme_threshold": 0.85, "skip_frozen": True},
    "max_water_level": {"extreme_threshold": 0.85, "skip_frozen": True},
    # Nowcast composite — blank when no precip, identical frames between
    # ~2-min model runs are expected.
    "comp_now":        {"extreme_threshold": 0.60, "skip_frozen": True},
    # Mosaic composite reflectivity is the only L4 mosaic product where
    # FROZEN is meaningful (it doesn't skip frozen). Raise the low-coverage
    # threshold from 5% (default) to 10% — a 7-day audit showed 97 FROZEN
    # warns concentrated in a single calm 6-hour window where coverage was
    # 5-9% and the field was legitimately static. Lifting the threshold
    # silences "quiet weather" without missing real stuck-feed conditions
    # (which typically lock at much higher coverage).
    "comp_ref":        {"frozen_min_cov_pct": 10.0},
    # CBAND L4 — image geometry differs from X-band (1800×1800 vs
    # ~700×700, wider field of view, different physics). Coverage,
    # extreme, speckle, and frozen detection are scale-invariant and
    # apply cleanly. The polar range_ring detector was tuned for X-band
    # geometry and would false-fire on CBAND, so we suppress it here.
    "CBAND":           {"skip_range_ring": True},
}


def l4_profile(identifier: str) -> dict[str, object]:
    """Merge any per-product overrides over the defaults."""
    return {**DEFAULT_L4_PROFILE, **L4_PROFILES.get(identifier, {})}


def is_step_named(product_id: str) -> bool:
    """Whether a product names its frames by step and overwrites them every run.

    Args:
        product_id: The product.

    Returns:
        True for the HRRR forecasts, whose file names never identify the bytes.

    Raises:
        KeyError: If the product is not published by this profile.
    """
    return bool(_product_cfg(product_id).get("step_named"))


def is_rewritten(product_id: str) -> bool:
    """Whether each run writes a product's frames again under the same names.

    Args:
        product_id: The product.

    Returns:
        True for the nowcast and the CoSMoS products, whose names give the time
        a frame is valid for and say nothing about the run that forecast it.

    Raises:
        KeyError: If the product is not published by this profile.
    """
    return bool(_product_cfg(product_id).get("rewritten"))


def image_path(product_id: str, image_name: str,
               unit: str | None = None) -> str:
    """Mirror the JS: unit-subdir products interpolate <images_dir>/<unit>/<name>.

    Args:
        product_id: The product.
        image_name: The frame, as its manifest named it.
        unit: Which unit's subtree, or None for the canonical one.

    Returns:
        A path relative to the published root.

    Raises:
        KeyError: If the product is not published by this profile.
        ValueError: If the product does not have this unit.
    """
    cfg = _product_cfg(product_id)
    image_dir = str(cfg["image_dir"])
    if not cfg.get("unit_subdir"):
        if unit is not None:
            raise ValueError(f"{product_id} is published in one unit only")
        return image_dir + image_name
    if unit is not None:
        return image_dir + unit_suffix(product_id, unit) + "/" + image_name
    canonical = str(cfg["unit"])
    if product_id == "fcst_temp":
        return (image_dir + TEMP_UNIT_SUBDIR.get(canonical, "F")
                + "/" + image_name)
    return image_dir + canonical.split("/", 1)[0] + "/" + image_name


# ==========================================================================
# Deployment profile
# ==========================================================================
#
# Everything above describes AQPI. A second deployment — XQPI, monitoring the
# FLOW radar on its own tree, watching a different radar and a different product
# set, so it swaps these tables wholesale rather than adding to them.
#
# Rebinding here rather than branching at every use site: `PRODUCTS`,
# `RADAR_FOLDER` and `RADAR_SILENT_FAIL_S` are imported by name across a dozen
# modules, and the helpers below (`image_path`, `l4_profile`) read the module
# globals at CALL time. So one rebind, before any check module imports this,
# reaches all of them. A fork would have to be kept in sync by hand across
# every check, label and threshold.
#
# Profile modules are pure data and must not import this module — the
# dependency runs one way only.
#
# `BACKEND_SOURCE` is the (tag, label) a backend-reading check reports when it
# has no more specific answer. AQPI and XQPI publish to different filesystem
# trees, so a tag baked into the check modules is right for one deployment and
# silently wrong for the other, the same class of error as giving CBAND's row
# the main tree's label before v0.5.6.
#
# The default names the role rather than the site, because this repo is
# public. A deployment puts its own name on the column with
# SENTINEL_SOURCE_TAG and SENTINEL_SOURCE_LABEL, applied below after the
# profile has had its say. Keep the tag two characters wide, as "RC" is, so
# the sparkline column stays aligned.
BACKEND_SOURCE: tuple[str, str] = ("FS", "Archive")

# The (tag, label) for a radar whose data sits in a tree other than the
# profile's default, which on AQPI is CBAND reading the SSCB tree. Same
# reasoning as BACKEND_SOURCE: the committed value is the role.
SPECIAL_TREE_SOURCE: tuple[str, str] = ("CB", "C-band")

# Does this deployment have a radarca-style HTTP display tier in front of the
# data? AQPI does, and most of the check stack is built on scraping it. XQPI
# does not: FLOW publishes to a filesystem tree and nothing serves it over
# HTTP. Phrased as a capability rather than `profile == "xqpi"` so a third
# profile has to state its answer instead of inheriting one by omission —
# which is how a check that can only ever fail gets shipped.
#
# SENTINEL_RADARCA_ENABLED=0 makes it False on a profile that has one.
HAS_RADARCA: bool = True

# Whether the network has CSU's web servers, radarca and radar-display. It
# stays True when radarca is turned off: the tilt frames come from
# radar-display, and RADARCA_SITE_CHECKS still watch radarca's own site.
HAS_DISPLAY_SERVERS: bool = True

# Human-facing name for this deployment. The frontend had "AQPI Sentinel"
# hard-coded in four places (the page title, the FAQ heading, the mobile
# "more" page's data-source line and the alert-email from_name), so an XQPI
# instance announced itself as AQPI and its alert emails would have been
# signed as AQPI. Served over /api/version so there is one source of truth
# rather than a fifth table that knows the answer independently.
SITE_NAME: str = "AQPI Sentinel"

# What the header names as this deployment's data source. AQPI's was the
# literal string "radarca.engr.colostate.edu" in the navbar and again on the
# mobile more-page, which asserts radarca as the source on an instance that
# never contacts it.
DATA_SOURCE: str = "radarca.engr.colostate.edu"

# Radar map geography, when the profile supplies its own. Empty means "use the
# AQPI table in api/routes/radars.py", which stays where it is because it
# carries a long provenance comment per radar and is not profile data.
#
# /api/radars/meta returned those nine hard-coded Bay Area radars on EVERY
# profile, with folder=None throughout and no FLOW at all — so the frontend
# had nothing to place, which is upstream of any map-extent work.
RADAR_META_OVERRIDE: dict[str, dict] = {}

# Where the map opens, when the profile wants somewhere other than the Bay
# Area. Empty means "keep MapView's own tuned constants", which is what every
# AQPI deployment has always used.
HOME_VIEW: dict = {}

# Regional map furniture this deployment has data for. The first four AQPI
# layers are Northern California: the static files are named
# `watersheds-huc8-norcal.geojson`, `rivers-norcal.json`, and
# `dams-norcal.json` (the "reservoirs" layer), and the gauge list is for the
# same area. On a profile watching a radar in Pasadena they would draw Bay Area
# geography 375 km off-screen. A named list rather than a boolean so a future
# deployment can have some and not others. scripts/fetch_hydrology.py builds
# the river and dam files, and the lake list that the search box has wherever
# there are rivers.
#
# burn_scars is the exception, and the reason this list carries a per-profile
# asset rather than one file. Its data is clipped per deployment and shipped as
# `burn-scars-<profile>.json`, so every profile with a file can offer it. See
# scripts/fetch_burn_scars.py for how those files are built. The cameras are in
# `cameras-<profile>.json` in the same way, from scripts/fetch_cameras.py.
MAP_OVERLAYS: tuple[str, ...] = (
    "watersheds",
    "rivers",
    "reservoirs",
    "stream_gauges",
    "burn_scars",
    "cameras",
)

# Geographic bounds for this profile's composite overlays, when it supplies
# them. Empty means "use MapView's own per-product table", which is AQPI's and
# is sourced from the upstream bundle. A profile that fills this in applies ONE
# box to all of its composites.
#
# COMP_EXTENT_PROVISIONAL says whether that box is sourced or assumed. It rides
# all the way to the API because a composite overlay placed on a guess looks
# exactly as authoritative as one placed on surveyed corners, and the
# difference matters: a QPE layer off by kilometres attributes rainfall to the
# wrong watershed.
# Per PRODUCT, not one box for the deployment: XQPI's composite_ref sits on a
# 936x760 UTM grid while its three QPE families render at a different aspect
# entirely, so a single extent would place three of them from a fourth's
# geometry. A product with no entry here cannot be placed and is left out of
# the map picker rather than offered and drawn wrong.
COMP_EXTENT: dict[str, dict[str, float]] = {}

# Which of those extents are assumed rather than sourced. Carried to the API
# and shown on the map: a placed overlay is pixel-for-pixel as convincing as a
# surveyed one, and a QPE layer off by kilometres attributes rain to the wrong
# watershed.
COMP_EXTENT_PROVISIONAL: tuple[str, ...] = ()

# Display names for the map's composite picker, when the profile's product ids
# are not the ones the frontend's own table knows.
PRODUCT_LABELS: dict[str, str] = {}

# Check modules that exist only because radarca does — every one of them talks
# to SETTINGS.base. Canonical here rather than in checks/__init__ because
# backend.registry needs it too and cannot import that package without a
# cycle, and because it is the same list on every profile: it describes which
# modules need an HTTP origin, not which network is being watched.
#
# Two things consume it. checks/__init__ skips importing these on a profile
# with no origin, and registry.register() REFUSES a check defined in one of
# them. The second is what actually makes it safe: the import skip only works
# while nothing else imports the module, and prewarm.py imports
# layer2_radar at module scope for EXPECTED_ABSENT_MOMENTS, which silently
# re-registered two permanently-failing L2 checks on the xqpi profile.
RADARCA_ONLY_MODULES: tuple[str, ...] = (
    "layer0_latency",          # 1 latency canary — probes SETTINGS.base directly
    "layer0_website",          # 4 L0 checks
    "layer1_product",          # 13 product checks (L1 + L3B parity inline)
    "layer1_vector",           # 3 static-asset checks
    "layer1_stream",           # 1 stream-canary check
    "layer2_radar",            # 6 per-radar checks + 1 fleet correlation
    "layer3_overlay",          # 1 Playwright overlay parity check
)

# A radarca check outside those modules.
RADARCA_ONLY_CHECKS: tuple[str, ...] = ("layer0.origin.episode",)

# The checks that stay when radarca is turned off. They ask whether its web
# server is up, and no product or radar is judged by them.
RADARCA_SITE_CHECKS: tuple[str, ...] = (
    "layer0.origin.alive",
    "layer0.website.public",
    "layer0.tls.cert",
)

# Published-image tree layout, relative to SETTINGS.backend_root. The main archive nests the
# products under realtime/product_images/; the secondary archive's XQPI tree puts them
# directly under PRODUCT_IMAGES/. Getting this wrong does not raise -- LB1
# reports "product directory does not exist" for every product, which reads
# like an outage rather than a misconfiguration.
PRODUCT_IMAGES_PREFIX: tuple[str, ...] = ("realtime", "product_images")

# Radars whose volumes land in a date-partitioned tree under backend_root, as a
# strftime template evaluated in UTC. AQPI's are flat under PRODUCTS/DROPS and
# so declare nothing here; CBAND is dated but lives on a separate mount and is
# handled by SENTINEL_SSCB_ROOT instead. See layer2_backend_radar._radar_path.
# AQPI's five X-bands, repointed from PRODUCTS/DROPS/<folder> to the raw
# arrival trees. DROPS holds the OUTPUT of Gen_X-band_QPE.py, one step
# downstream, so the check answered "is the DROPS producer alive" rather than
# "is this radar delivering". On 2026-10-05 that producer stopped at 04:07 UTC
# and all five checks failed for 12 h while XSCR, XSCV and XSWR were arriving
# within a minute throughout — three false alarms out of five, and the two
# that were right (XEBY 56 min, XSCW 433 min) were right by coincidence.
#
# Directory names are NOT derivable from the radar id: XEBY's tree is `EBAY`,
# with no leading X. The table is the mapping.
#
# CBAND is absent deliberately — it is caught earlier by _special_trees() via
# SENTINEL_SSCB_ROOT, which already points at its own dated tree on the secondary archive.
# Dated directory trees, per radar. A consequence worth knowing before adding
# one: there is no directory for a new UTC day until that day's first file
# lands, so a check that reads only today's path conflates "the day just
# started" with "nothing is arriving". Measured over the 25 days to
# 2026-10-12, that produced all three of layer2.backend.XSCR's non-pass runs
# and 15 of layer2.backend.fleet's 21, every one inside the first ten minutes
# of a UTC day. LB2 resolves across the rollover by looking back one day --
# see the comment in layer2_backend_radar.run() for why that is a look-back
# and not a grace window.
RADAR_DATED_TREE: dict[str, str] = {
    "XEBY": "EBAY/%Y/%m/%d",
    "XSCR": "XSCR/%Y/%m/%d",
    "XSCV": "XSCV/%Y/%m/%d",
    "XSCW": "XSCW/%Y/%m/%d",
    "XSWR": "XSWR/%Y/%m/%d",
}

# How a backend check decides HOW FRESH the data is. This is a property of the
# published tree, not a preference, so it is declared per profile.
#
# AQPI stays on mtime, deliberately — but the FIRST justification for that was
# the wrong test, so it is worth stating which evidence actually holds.
#
# The wrong test was "newest-by-mtime is the same FILE as newest-by-filename".
# Masking does not require mtime to pick a different file. It only requires
# mtime to be newer than the observation the file DECLARES, and a publisher
# that re-touches its newest frame each cycle satisfies that while the two
# measures keep agreeing. Measured on XQPI's qpe_15min while its pipeline was
# stalled: newest frame mtime 1 minute old, declared timestamp 121 minutes
# old, and the two measures agreeing throughout because it is one file.
#
# The right test is the per-frame offset. Measured on the AQPI deployment 2026-10-04
# across all 31 frames of rain15min, composite_ref_max and rainrate: every
# frame is written 2.25-2.48 min after its own declared time, with a spread of
# 0.04-0.18 min within a product. Reproduced independently on ~62 frames per
# product (both unit subtrees), same medians to a hundredth. That is a fixed
# publish latency, not re-touching — anything re-touching would leave the
# older frames with large, scattered offsets the way XQPI's do (119, 121, 149
# minutes), and would put the NEWEST near zero while the rest scattered. The main archive's
# newest-frame offsets are 2.30 / 2.32 / 2.25 against rest-medians of 2.39 /
# 2.35 / 2.28 — flat. The two signatures differ in a direction nothing else
# produces, which is what makes this test discriminating rather than merely
# consistent.
#
# TO RE-MEASURE: iterate the MANIFEST's steps and look up each imageName. Do
# not glob the images directory. The orphans these trees accumulate never age
# out, so a directory walk picks up deployment-day residue. On the archive that is a
# pocket of 2026-09-17 files which drag the observed spread from 0.21-0.82 out
# to 19.76 minutes and invite widening a threshold on the strength of stale
# files. The manifest is the sampling frame for the same reason it is the
# freshness basis: it is the product, and the directory is a cache with litter
# in it.
#
# AQPI's DROPS tree is separately not uniform — ebay holds flat `.drops` files
# while scvw holds a nested `2026/` directory — so the directory's own mtime is
# the only LB2 basis that works across all six radars.
#
# XQPI must NOT use mtime anywhere, and that is broader than it first looked:
# the daily gzip sweep is confined to the raw volume tree, but the newest-frame
# re-touch above affects the published products too. See profiles/xqpi.py.
LB1_FRESHNESS: str = "newest_mtime"   # newest file's mtime in the images dir
LB2_FRESHNESS: str = "filename"

# === The CoSMoS cycle manifest ===
#
# The CoSMoS driver writes one JSON file after every cycle, whatever the
# outcome, beside product_images rather than inside it (agreed 2026-11-21,
# wiki plans/74- §4 item 1). Sentinel reads it for three checks: the cycle's
# outcome (74- item 3), the manifest's own age (item 11), and the reason an
# LB1 CoSMoS product is late.
COSMOS_MANIFEST_REL: tuple[str, ...] = ("realtime", "cosmos_cycle", "manifest.json")
# The LB1 products the CoSMoS cycle publishes. Empty on a profile without
# CoSMoS, which leaves the two manifest checks unregistered.
COSMOS_PRODUCTS: tuple[str, ...] = (
    "water_level", "water_depth", "max_water_level", "max_water_depth")
# The outcomes in which a cycle declined to run on purpose. The first is
# upstream (HRRR short), the second is the warmstart rebuild holding the lock.
COSMOS_SKIP_OUTCOMES: frozenset[str] = frozenset(
    {"skipped_incomplete_hrrr", "skipped_warmstart_running"})
# Item 11's bounds on the manifest's age, and the bound under which it may
# explain a late product. Joseph's decisions of 2026-11-23 (74- item 3). The
# driver runs hourly, the widest gap between manifests measured is 83 min
# (a rebuild-blocked cycle) and the widest the schedule allows is about
# 105 min (a 50 min rebuild blocking one cycle). Past 150 min the driver has
# missed a write it should have made, so the manifest no longer vouches for
# the current gap. Dropping the 01:00Z cron entry (item 9) would make a
# scheduled gap of about 165 min, and these must move with it.
COSMOS_MANIFEST_WARN_S: float = 150 * 60
COSMOS_MANIFEST_FAIL_S: float = 240 * 60
# The product age past which no manifest reason excuses a late LB1 CoSMoS
# product. The longest legitimate gap seen is 184 min, on 2026-11-23 (a t23z
# skip followed by a warmstart stand-down, from 00:21:30Z to the 03:00Z
# cycle's publish at 03:25:30Z).
# A third cycle in a row that publishes nothing reaches about 240 min, which
# the schedule does not explain. Joseph's decision of 2026-11-23.
COSMOS_GAP_CEILING_S: float = 240 * 60

# === The stream-flow files ===
#
# The map's gauge charts and two checks read these (backend/stream_files.py). Both are strftime
# templates under backend_root, and empty on a profile without them. The forecast is named for the
# model run's hour and the observations for the UTC day.
STREAM_FORECAST_FILE: str = "PRODUCTS/National_Water_Model/%Y/%m/%d/%H/NWM_Forecast_%Y%m%d_%H.csv"
STREAM_OBSERVED_FILE: str = "PRODUCTS/StreamGauge_Stations/%Y/%m/%d/USGS_streamflow_by_station.csv"
# Time since the newest file was written. Both are hourly. In the 60 days to 2027-01-01 the longest
# gap of the forecast, and of the USGS job before this one, was 120 min, after one missed run. Past
# 250 min at least three runs are missing.
STREAM_WARN_S: float = 130 * 60
STREAM_FAIL_S: float = 250 * 60
# A forecast with values for fewer reaches than this is taken as cut short. Each file has all 437
# reaches of the gauge list.
STREAM_MIN_REACHES: int = 400
# Gauges with a reading in the 3 hours before the file was written. 214 of the 468 stations
# report, and 208 to 214 had one in each 3-hour stretch of the first file's 34 hours (2027-01-01).
STREAM_RECENT_H: int = 3
STREAM_MIN_GAUGES: int = 150

# === The daily CoSMoS skill score ===
#
# Scores yesterday's CoSMoS cycles (UTC day) against NOAA CO-OPS observations
# at the gauges below, from the station-file copies the model host's archiver
# puts on K2 (backend/cosmos_skill/). Registered only where the cycle manifest
# checks are, see COSMOS_SKILL_ENABLED at the end of this file.
#
# Station files, relative to backend_root: YYYY/MMDD/forecast_<cycle>_his.nc.
COSMOS_HIS_REL: tuple[str, ...] = ("realtime", "cosmos_archive", "his")
# The CO-OPS gauges scored, by station id. These are the seven that publish
# water level and tide predictions on NAVD88 (cosmos-skill, 2026-11-29); the
# other ten `coops_` stations in the station files have no NAVD88 datum at NOAA.
COSMOS_SKILL_GAUGES: tuple[str, ...] = (
    "9414290",
    "9414523",
    "9414750",
    "9414863",
    "9415020",
    "9415102",
    "9415144",
)
COOPS_API_URL: str = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
# Seconds on each phase of a CO-OPS request, and on the whole request. The
# whole-request limit is the one that bounds a server that trickles bytes.
COOPS_CONNECT_TIMEOUT_S: float = 10.0
COOPS_READ_TIMEOUT_S: float = 30.0
COOPS_REQUEST_TIMEOUT_S: float = 60.0
# Attempts per request (the first included), and the wait before the second,
# doubled for each later one. Only transport errors, 429 and 5xx are retried.
COOPS_ATTEMPTS: int = 3
COOPS_BACKOFF_S: float = 2.0
# Pause after each request that reached NOAA, as cosmos-skill does. A day's
# 14 requests then take about 10 s and a rerun sends none.
COOPS_PACE_S: float = 0.5
# A day is scored from this UTC hour of the next day. The last cycle of a day
# forecasts about 20 h ahead, so its observations are in by about 20:00Z.
COSMOS_SKILL_HOUR_UTC: int = 22
# The newest days checked on each tick for one never scored or one to retry. A
# week covers the 62 h of retries below and a Sentinel that was down for days.
COSMOS_SKILL_LOOKBACK_DAYS: int = 7
# A day that came out partial, missing or failed is tried again after this
# long, and the gap doubles after each try. Six tries in all then span 62 h,
# so a share that is down for two days costs no day its score.
COSMOS_SKILL_RETRY_GAP_S: float = 2 * 3600
COSMOS_SKILL_MAX_ATTEMPTS: int = 6
COSMOS_SKILL_TICK_S: float = 900.0
# Seconds one look-up or write of the scores in Postgres may take.
COSMOS_SKILL_DB_TIMEOUT_S: float = 30.0
# The cycles run hourly and a normal day has 22 to 23 station files (cosmos-skill, 2026-11-22
# to 11-28). A day with fewer read is "partial" and retried, since the archiver may still be
# copying.
COSMOS_SKILL_MIN_CYCLES: int = 20
# Seconds one station-file read or listing may take on K2, and one whole day.
COSMOS_SKILL_FILE_TIMEOUT_S: float = 60.0
COSMOS_SKILL_DAY_TIMEOUT_S: float = 900.0
# Station-file and CO-OPS values beyond this many meters are fill, not water.
COSMOS_SKILL_MAX_ABS_M: float = 100.0
# Under SETTINGS.data_dir, so a rerun of a day sends no request.
COSMOS_SKILL_CACHE_REL: tuple[str, ...] = ("cosmos_skill", "coops")

# How often the LB1 checks STAT the filesystem. Not the publish cadence, and
# deliberately unrelated to it.
#
# LB1 used to take its sampling interval from PRODUCTS[pid]["cadence_s"], the
# UPSTREAM PUBLISH interval, on the reasoning that there is "no value in
# running faster than the product is published". That reasoning is wrong, and
# it aliased 11 of 13 products 1:1 against their own publish rate:
#
#     water_depth, water_level, fcst_temp,
#     fcst_total_precip, fcst_total_precip_cum   3600 s sampled at 3600 s
#     fcst_precip_rate                            900 s sampled at  900 s
#     qpe_15min, qpe_1hr, precip_rate_radar,
#     comp_ref, comp_now                          120 s sampled at  120 s
#
# Sampling a signal at its own period fixes nothing and costs three things:
# detection latency equal to a full publish interval at arbitrary phase; a
# derived "observed cadence" that is an artifact of the sampler rather than a
# property of the product (measured 2026-10-12 on water_*: intervals read as
# 31-170 min, entirely the instrument, because two consecutive hourly
# publishes land in one sampling gap); and an admin threshold edit that does
# not take effect for up to an hour. The last one was observed directly --
# max_water_* picked up a panel edit within 2 minutes while water_* had last
# run 40 minutes earlier, and the only difference between them was this key.
#
# 120 s is not a fitted number and nothing is judged against it. It is the
# rate max_water_depth/max_water_level have already run at in production
# (their cadence_s is None, so they fell through to the old `or 120`), it is
# the fastest publish any product has, and it leaves >=7x oversampling on the
# slowest. A product that genuinely needs slower filesystem polling sets
# `backend_cadence_s` in PRODUCTS; nothing does today.
#
# L1 is NOT affected and must not be: it fetches over HTTP from radarca, takes
# its interval through derive_check_cadence() at half the publish rate, and
# raising its rate would add load to someone else's public service.
BACKEND_PRODUCT_CADENCE_S: int = 120

# Per RADAR, not per profile. The two producers on AQPI name their files
# differently and nothing reconciles them:
#
#     aqpi.scvw-20261005-162541_317_2_2_PPI.netcdf   the five X-bands
#     AQPI.SSCB_20261005_162356.nc                   CBAND
#
# Lowercase against uppercase, hyphen against underscore. A single pattern
# fitted to the X-bands matched 0 of 295 CBAND files, and _newest_declared
# raises when nothing matches — which LB2 renders as "no data directory for
# the current UTC day" against a directory holding 295 current files. One
# shared pattern would have traded three false failures for a fourth, on the
# one radar that reads a different tree and is therefore the discriminator any
# fleet correlation would rest on.
RAW_VOLUME_TS_RE: dict[str, str] = {
    "XEBY":  r"^aqpi\.[a-z]+-(\d{8})-(\d{6})_",
    "XSCR":  r"^aqpi\.[a-z]+-(\d{8})-(\d{6})_",
    "XSCV":  r"^aqpi\.[a-z]+-(\d{8})-(\d{6})_",
    "XSCW":  r"^aqpi\.[a-z]+-(\d{8})-(\d{6})_",
    "XSWR":  r"^aqpi\.[a-z]+-(\d{8})-(\d{6})_",
    "CBAND": r"^AQPI\.SSCB_(\d{8})_(\d{6})",
}

# ==========================================================================
# LB3 — Backend processing: composite participation and the DROPS producer
# ==========================================================================

# Which published product the participation checks are about.
#
# `layer3.composite.<RADAR>` carries a radar id as its target, so it groups
# under that radar on the dashboard. The fault it reports is the composite's:
# a radar arriving on time with no block in the latest run means the composite
# ran short, and what an operator needs is the composite named with the radars
# it is missing. The Products rail reads this to put that row in one place.
#
# Declared per profile rather than derived, because nothing links a run log
# directory to a product id. The run log is one directory and each profile
# publishes its composite under whatever id it chose.
COMPOSITE_PRODUCT: str = "comp_ref"

# === The PRIMARY source: the composite's own per-run log ===
#
# One file per run, ~720/day, named <target>_startproc_<when>.txt, retained
# about 7 days. Each carries a block per radar it actually processed: [M]
#
#     ************************** RADAR: XEBY **************************
#     filename: .../recentfiles//XEBY/XEBY_volume_20261005-170754_drops.nc
#     GetNetCDFdim: #radials = 2719  #gates (rangebins) = 675  #sweeps = 4
#     radar height = 608.7m
#     radar lon, lat = -122.062,37.8156
#     startDateTimeScan  = 2026-10-05T17:07:54Z
#     endDateTimeScan    = 2026-10-05T17:12:00Z
#     secondsStarttoEnd = -246
#
# Strictly better than the receipt, in three ways:
#
#   * `GetNetCDFdim` with real dimensions proves the file was OPENED AND READ.
#     A radar block is therefore evidence of INGESTION. The receipt only ever
#     showed what `ls | tail -1` selected, which is what the composite was
#     OFFERED — a weaker claim, and the check's wording had to say so.
#   * `secondsStarttoEnd` is the contribution age as the composite itself
#     computed it, so nothing has to be re-derived from filenames.
#   * These files are written ONCE PER RUN and the next run is 120 s later, so
#     the second-newest is always complete. That retires the whole
#     settle-window + stat-bracket + hold-down scheme for the primary path:
#     there is no torn read to defend against if you never read the file that
#     is being written.
#
# What it does NOT carry is absence. The `ls: cannot access` lines go to stderr
# and land in a rolling log that is TRUNCATED every run, so it is no use as
# history. Absence has to be inferred from a MISSING radar block — still
# positive evidence, since the block appears for every radar that was ingested.
COMPOSITE_RUN_LOG_DIR: str = "PRODUCTS/Composite_QPE/log_SRI"

# The composites whose files are counted once a day for the daily report
# (backend/composite_files/): the id a count is stored under, the report's name
# for it, and its folder relative to backend_root, which holds YYYY/MM/DD
# folders. The rain-rate composite also feeds the 15-minute and 1-hour totals.
COMPOSITE_FILE_SETS: dict[str, tuple[str, str]] = {
    "rain_rate": ("Rain rate", "PRODUCTS/Composite_QPE/composite_SRI"),
    "reflectivity": ("Reflectivity", "PRODUCTS/Composite_QPE/composite_MAX"),
}
# One file per run, named for its nominal time in UTC. On 2026-12-26 the two
# folders held 701 and 716 of 720, and no other files.
COMPOSITE_FILE_TS_RE: str = r"^COMP_(\d{8})_(\d{6})\.nc$"
COMPOSITE_FILE_CADENCE_S: int = 120

# Bound on the per-run log listing. ~720/day x 7 days retained is ~5,000, so
# this is headroom rather than a limit in normal operation.
#
# Names are parsed, never stat()ed, and that choice now has a figure on it
# rather than an instinct. Timed on the AQPI deployment over the mount the container
# sees, 4,321 entries, idle server: [M]
#
#     scandir, names only              24 ms cold, 1.7-2.2 ms warm
#     scandir + stat() per entry      823 ms          <- 34x
#     the full LB3 read (list+filter+select)  5.2 ms
#
# 26 ms against a 120 s cadence is a 0.02% duty cycle. The stat variant is
# already 16% of FS_TIMEOUT_S on an IDLE server, and a per-entry stat over NFS
# is the shape of operation that degrades non-linearly under load, so 823 ms
# idle can be seconds when the server is busy.
#
# === The margin is in the scaling, not in today's numbers ===
#
# Cold cost is roughly linear in entry count. At this cap the names-only read
# would be ~120 ms; the stat variant would be ~3.8 s, inside a hair of the 5 s
# timeout. The two approaches only diverge dangerously once the directory
# grows -- so this cap guards against unbounded growth rather than buying
# performance, and growth is a live failure mode on this system rather than a
# hypothetical: /web-files/LOGS sits at 27 GB unrotated, and the NEXRAD_L2
# trees disappeared entirely without anyone noticing. "The reaping quietly
# stops" is a thing that happens here.
#
# Of 4,321 entries, 4,320 matched the name pattern; the one that did not is
# online_composite_SRI.log, the rolling file that would have been wrong to
# parse, so the filter excludes exactly the right thing. [V]
MAX_RUN_LOG_ENTRIES: int = 20_000

# The composite's input receipt, relative to backend_root. Written by the
# composite driver immediately before it reads the file back.
#
# Retained as a FALLBACK only, for when the per-run log directory is absent or
# unreadable. It answers a weaker question and carries the torn-read hazard
# documented at COMPOSITE_RECEIPT_SETTLE_S, so a verdict sourced from it is
# tagged in the payload rather than silently substituted.
COMPOSITE_RECEIPT: str = "PRODUCTS/Composite_QPE/radarfiles_for_comp.txt"

# A SECOND receipt exists on xqpi — radarfiles_for_comp2.txt, same format,
# different FLOW volume, different cadence, 2 min behind the first. There is a
# composite2/ directory beside composite_SRI/ and composite_MAX/, which is the
# obvious explanation and is NOT evidence for it. [U]
#
# Named rather than globbed deliberately: a glob would silently pick whichever
# the filesystem returned first, and the two disagree about which FLOW volume
# is current. If comp2 ever needs monitoring it gets its own check with its own
# name, not a wildcard that makes the answer depend on directory order.
COMPOSITE_RECEIPT_ALT: str | None = None

# Our radar id → the directory component that identifies it in the receipt.
#
# NOT derivable in either direction, which is why it is a table:
#   the X-bands appear under their radar id   (.../recentfiles//XSCR/...)
#   CBAND appears as SSCB                     (.../recentfiles//SSCB/...)
# while RADAR_FOLDER calls those scrz and sscb. Three different spellings of
# the same radar across three files; see RADAR_DATED_TREE for the same lesson.
#
# === Why NEXRAD is absent, and why that is not an oversight ===
#
# The composite driver's own arrays intend NINE inputs:
#     radarX=("XEBY" "XSCR" "XSCV" "XSCW" "XSWR")
#     radarS=("KBBX" "KDAX" "KMUX")
#     radarC=("SSCB")
# The three NEXRAD directories under web-files/NEXRAD_L2 do not exist at all,
# and their recentfiles trees hold zero files. That predates the 13 days the
# rotated log covers, so it is a standing condition and not an incident.
#
# Deriving `expected` from those arrays would therefore make this check fire
# immediately and permanently on something nobody is going to fix tonight,
# which is how a check becomes one people learn to scroll past — the exact
# failure mode we are repairing in LB2. So expected is an explicit list of the
# radars this profile MONITORS FOR ARRIVAL and that the composite is
# configured to include. Whether S-band input is still intended is a real
# question for the AQPI team, raised separately rather than answered by a
# monitoring threshold. [U]
#
# === NEXRAD, added 2026-10-12, and why it was absent before ===
#
# An earlier version of this comment justified excluding KBBX/KDAX/KMUX on the
# grounds that "the three NEXRAD directories under web-files/NEXRAD_L2 do not
# exist at all, and their recentfiles trees hold zero files". That observation
# was true and the conclusion drawn from it was wrong: it was an OUTAGE, not a
# design. The composite owner, 2026-10-12: NEXRAD acquisition stopped when the main archive was
# rebooted on 2026-09-17, the ldm process never restarted, and someone brought
# it back manually around 2026-10-06 00Z. The composite driver's own arrays
# have always intended nine inputs.
#
# Measured since: KBBX, KDAX and KMUX are each in the published composite's
# RadarNamesInComposite at 720 of 720 timesteps across 2026-10-11 — a full day
# at 2-minute cadence, not a handful of samples. [M]
#
# The general lesson, which is why this paragraph is long: an expected-set
# fitted to a window is blind in exactly the window that mattered. Four samples
# would not have been enough to put them back either.
COMPOSITE_EXPECTED_RADARS: dict[str, str] = {
    "XEBY":  "XEBY",
    "XSCR":  "XSCR",
    "XSCV":  "XSCV",
    "XSCW":  "XSCW",
    "XSWR":  "XSWR",
    "CBAND": "SSCB",
    "KBBX":  "KBBX",
    "KDAX":  "KDAX",
    "KMUX":  "KMUX",
}

# Contribution-age bands. ONE UNIFORM PAIR, not per radar.
#
# === Why the per-radar derivation was wrong ===
#
# This was `that radar's own silence limit + a pipeline budget`, which is
# principled and does not work. Measured over 2 complete days, 1,440 composite
# runs, 8,298 contributions: [M]
#
#   radar   present     p50     p90      p99      max   fires at derived band
#   XSCR     100.0%    202s    260s     263s     403s   0.00%  <- NEVER fires
#   SSCB     100.0%    320s    408s     464s    1424s   0.07%
#   XSWR      97.8%    171s   4880s   76376s   83696s   16.62%
#   XSCV      97.0%    111s    204s   71153s   71153s   4.94%
#   XEBY      96.2%    249s    321s    2829s    3983s   4.11%
#   XSCW      85.2%    206s  64779s   64828s   64828s   25.26%
#
# One rule, and it is blind on XSCR (max 403 s against a 1,080 s band — it can
# never fire, on the one radar that is never late) while firing on a quarter of
# XSCW's runs. The derivation inherited a mismatch: RADAR_SILENT_FAIL_S was
# fitted to radarca REPORTING cadence, so building a composite-ingestion band
# on it is a borrowed figure one level removed from what it describes.
#
# A percentile band was considered and is worse. 2x p90 hands XSCW a 36-hour
# limit, because its p90 of 64,779 s IS the pathology — it spent that time
# blending stale data. A percentile band fails exactly when the tail is the
# fault.
#
# === Why NOT to normalise per radar, which is the load-bearing part ===
#
# The per-radar variation IS the signal. A band tuned to each radar's own
# history would silence precisely the radars that misbehave — it would encode
# XSCW's 18-hour staleness as normal for XSCW. Under one uniform band XSCR and
# SSCB stay quiet because they are never stale, and XSWR/XSCW/XSCV are loud
# because they are. That difference is a finding, not a tuning artefact.
#
# 900 s sits in the thinnest part of the pooled distribution and clear of the
# healthy mode (p50 111-320 s; the four well-behaved radars p90 204-408 s):
#
#   [0,300) 77.05%  [300,420) 12.89%  [420,600) 1.53%
#   [600,900) 0.39%   <- the gap
#   [900,1800) 1.02%  [1800,inf) 7.11%
#
# !!! The ~8% expected fire rate measures the C-band producer host, not this threshold.
#     The composite applies NO staleness guard to its radar inputs
#     (`ls -1rt | tail -1`, any age), which is how an 18-hour-old volume gets
#     blended into a composite that reports itself current. Add the guard and
#     the tail disappears and these alarms stop. The rate is the detector
#     reading the defect it was built to detect — not a threshold to tune away.
#
#     And read it as 8% of (run x radar) PAIRS, not of distinct staleness
#     events. The same stuck file is re-blended every cycle until something
#     replaces it: XSWR's 22:10:40 volume was still being picked up three runs
#     later with an identical start time and an age growing by exactly the run
#     interval. One stuck file therefore inflates the rate by however many
#     cycles it survives, so 8% is NOT 8% of composites being independently
#     wrong. It is also a direct argument for the hold-down — without a
#     persistence requirement a single stuck file would page every cycle for
#     as long as it stayed stuck.
COMPOSITE_CONTRIB_WARN_S: int = 600
COMPOSITE_CONTRIB_FAIL_S: int = 900

# Per-radar overrides, for when a radar genuinely earns its own number.
# Deliberately empty: see above for why per-radar tuning would hide the fault.
COMPOSITE_CONTRIB_OVERRIDE_S: dict[str, tuple[int, int]] = {}

# The receipt is truncate-then-append with no temp file and no rename:
#
#     echo "Radar files for composite:" > $filelist     # truncates
#     ... ls -1rt .../$radar/*_drops.nc | tail -1 >> $filelist   # appends
#
# A read landing inside that window sees a SHORT file, and the bias is
# directional rather than random: the appends run X-band, then NEXRAD, then
# SSCB, so a torn read systematically under-reports CBAND and over-reports the
# X-bands. A check that trusted a torn read would manufacture "CBAND absent
# from the composite" alarms at some steady rate forever.
#
# Completeness cannot be judged from the content, because a complete file and
# a nearly-complete one differ by exactly the line we would be looking for.
# So the check brackets its read with stat() and requires the mtime to be
# unchanged, and additionally waits out this settle window when it arrives
# mid-rewrite. 5 s against a write that is a handful of filesystem ops.
COMPOSITE_RECEIPT_SETTLE_S: float = 5.0

# The DROPS producer's own staleness limit, for the INFORMATIONAL check.
#
# DROPS holds the output of Gen_X-band_QPE.py. Nothing in the live product
# chain reads it, which is why LB2 no longer gates radar health on it — but a
# processing step that dies silently for 12 hours still deserves a signal, and
# on 2026-10-05 it got none because the only thing watching it was watching it
# for the wrong reason.
#
# 1 h: generous on purpose. This check exists to notice death, not lateness,
# and it is deliberately non-paging (see alerts.yaml). [Q]
DROPS_SILENT_INFO_S: int = 3_600

# DROPS entries are CREATED, never overwritten in place — every entry carries
# its own scan timestamp and there is no fixed-name entry, verified against a
# 629-entry day directory with no dotfiles. So a DAY DIRECTORY's mtime is a
# true "something last landed here" time.
#
# That is the level it was verified at, and from v0.7.0 until 2026-10-12 the
# producer check applied it one level up, stat'ing the RADAR FOLDER. Measured:
# every radar folder holds zero direct files and exactly one year directory, so
# output lands in <radar>/2026/10/05/ and never touches <radar>. See
# Layer3DropsProducerCheck._drops_newest — the check now walks to the files.
# Read ONLY by Layer3DropsProducerCheck, which watches whether
# Gen_X-band_QPE.py is still producing. The tree under backend_root is stale as
# of 2026-10-12, so that check should be reporting a stalled producer — which
# is what it is for, and why it is warn-capped and non-paging.
#
# WHETHER THE PRODUCER STOPPED, OR THIS COPY WAS ABANDONED the way
# `recentfiles` was on the same share the same day, is [U] and LEANS to the
# former. Probed 2026-10-12: no live DROPS tree at five candidate paths on
# the secondary archive or the main archive; all five radar folders quiet simultaneously, which is
# producer-level rather than radar-level; the script itself sits on the C-band producer host at
# /home/ldm/radar_proc/Gen_X-band_QPE.py and is not running as a process. What
# that does NOT distinguish is a cron job between runs from a stopped one, and
# ldm's crontab needs privilege nobody on this side has. Five guessed paths is
# also not an exhaustive search.
#
# Do not reach for the published qpe_* products to settle it — they derive from
# COMP_* composite files and were 0-2 min fresh while this tree was over a week
# quiet. See Layer3DropsProducerCheck.
#
# THE OLD AGE WAS COINCIDENCE, AND THE CHECK COULD NOT SEE RECOVERY. Listing
# resolved it on 2026-10-12: every radar folder holds 0 direct files and 1 year
# directory. All five folders read an identical 182 h and are owned by a
# different user from their contents, so that mtime was a SWEEP over their
# direct entries at 2026-10-04 22:07 — not output arrival. The newest file is
# ~6 h later, and both round to 182 h at hour granularity, which is the only
# reason they looked like they agreed.
#
# The consequence that mattered more than the wrong number: if the producer
# resumed, files would land in a new day directory and the folder mtime would
# stay frozen, so the check would report the same stall forever. Its agreement
# with reality during a real stall was therefore no evidence that it worked —
# a frozen clock and a stopped producer are indistinguishable in exactly that
# state, which is the state it was observed in. Fixed by walking to the files.
#
# Per-level mtimes in that tree remain irregular in ways nobody has explained
# (2026/09 reads older than its own child 2026/09/30). Deliberately recording
# no theory: it is exactly the kind of pattern that invites one, and the
# producer is the thing to look at if the crontab says still-scheduled.
#
# NOT a radar volume source. LB2 used to fall back to this layout for a radar
# in neither tree table; see layer2_backend_radar._radar_path for why that is
# now a startup error.
DROPS_TREE: str = "PRODUCTS/DROPS"

# ---------------------------------------------------------------------------
# Rendered radar moment frames
# ---------------------------------------------------------------------------
#
# The PNGs the map draws per radar, on the published tree rather than behind
# radarca. Sentinel fetched these over HTTP until now, which made the map
# depend on an origin whose p90 on a status endpoint ran 8-13 s with
# half-hourly episodes reaching 42 s, for bytes already sitting on a mount it
# reads for every other check.
#
# Observed on the AQPI deployment 2026-11-20 under SENTINEL_BACKEND_ROOT, which is
# /backend/projects/aqpi/XBand/web-files there. All six radar folders carry
# current frames; ebay's 19:47 frame was on disk while this was written.
#
# The prefixes on disk match MOMENT_TO_PREFIX_DEFAULT and its CBAND special
# case exactly, which had never been checked against the tree before: the
# five X-band folders publish CorrReflectivity, CorrDifferentialReflectivity,
# FilteredPhiDP and Velocity, and sscb alone publishes PhiDP and RhoHV. So
# the X-band RhoHV gap in EXPECTED_ABSENT_MOMENTS is a property of the tree
# rather than of radarca's API.
RADAR_PLOTS_TREE: str = "PRODUCTS/Chivo/plots/{folder}/%Y/%m/%d"

# One frame in that directory. `{ts}` marks where the timestamp sits; the
# rest is matched literally, so a sibling product in the same folder cannot
# be mistaken for a frame.
#
# Each directory also holds one <folder>_<prefix>_colorbar.png, which is the
# moment's legend rather than a frame. It carries no timestamp, so this
# pattern excludes it without needing a separate rule.
RADAR_PLOTS_NAME: str = "{folder}_{prefix}_{ts}.png"
RADAR_PLOTS_TS_RE: str = r"\d{8}-\d{4}"
RADAR_PLOTS_TS_FMT: str = "%Y%m%d-%H%M"

# === NEXRAD frames, rendered on the backend since 2026-11-23 ===
#
# The three S-band sites the composite reads. An AQPI copy of XQPI's NEXRAD
# plotter draws each one's 0.5 degree CorrReflectivity from the same DROPS
# volumes the composite ingests, every five minutes from ldm's crontab. It
# replaced a root-owned job that stopped on 2026-07-01 and was never
# relaunched, whose frames still sit under Chivo/plots with another name.
#
# Its own layout rather than RADAR_PLOTS_*, because it keeps the XQPI
# plotter's: a moment directory, the K-prefixed site, the elevation in the
# name and seconds in the stamp. The day directory and the stamp both come
# from the sweep's start in UTC. A render in progress is named
# <frame>.png.<pid>.tmp.png, which the anchored name pattern rejects.
#
# Kept apart from RADAR_FOLDER, which the L2, LB2, LB3 and L4 checks iterate.
# Listing these sites there would register radar checks the NEXRAD feed has
# no data for.
NEXRAD_SITES: tuple[str, ...] = ("KBBX", "KDAX", "KMUX")
# Every NEXRAD radar a check here may target, which today means the LB3
# composite checks. Their alarms open and are recorded but never notify
# anyone (Joseph, 2026-11-23: users must not receive warnings about the
# NEXRAD radars). Kept apart from NEXRAD_SITES, which says whose frames
# the map can draw, so the two can change independently.
NEXRAD_RADARS: frozenset[str] = frozenset({"KBBX", "KDAX", "KMUX"})
NEXRAD_PLOTS_TREE: str = "PRODUCTS/Chivo/nexrad/%Y/%m/%d/{radar}/{prefix}"
NEXRAD_PLOTS_NAME: str = "{radar}_{prefix}_0.5_{ts}.png"
NEXRAD_PLOTS_TS_RE: str = r"\d{8}-\d{6}"
NEXRAD_PLOTS_TS_FMT: str = "%Y%m%d-%H%M%S"
# Reflectivity is the only moment the plotter draws.
NEXRAD_MOMENT_PREFIX: dict[str, str] = {"Reflectivity": "Reflectivity"}

# === radar-display is a directory on the main archive, not only a website ===
#
# radardisplay.engr.colostate.edu serves this tree verbatim: the URL path
# /<RADAR>/images/el_<n>/<moment>_<frame>.png is the path on disk under here.
# Two frames fetched over HTTP on 2026-11-21 matched the files byte for byte.
#
# So the per-elevation tilts need a path rather than a renderer, and the tilt
# routes read them the way every product already does, with the HTTP origin
# left as the fallback for a deployment that mounts nothing.
#
# Relative to backend_root, which on AQPI is the web-files root that holds it.
# Empty means this profile has no mounted copy; XQPI mounts only the secondary archive, and
# FLOW's tilts live under the AQPI root on the main archive, so XQPI needs SENTINEL_TILT_ROOT
# pointed at a main archive mount rather than a path derived from its own.
TILT_TREE: str = "htdocs"

# Where one tilt's frames and metadata sit inside that tree. `{radar}` is the
# uppercase id as the URL spells it, which is also how the directory is named.
TILT_IMAGE_DIR: str = "{radar}/images/el_{el}"
TILT_JSON_DIR: str = "{radar}/json/el_{el}"

# ---------------------------------------------------------------------------
# Layer 4 image QC targets
# ---------------------------------------------------------------------------
#
# Which radars and products get a frame opened and inspected each cycle.
# Declared here rather than written into layer4_image, because the ids differ
# per profile and the list was AQPI's six radars and three products inline.
#
# The three mosaic entries are the products that render real imagery rather
# than a placeholder. CBAND rides the xband kind because it shared radarca's
# xband endpoint, and its L4 profile skips the polar range-ring detector.
L4_XBAND_TARGETS: tuple[str, ...] = ("XSCV", "XSCW", "XSCR", "XSWR", "XEBY", "CBAND")
# The last three were added 2026-11-24 so each CoSMoS cycle's frames reach the
# archive, which is the history the explorer page reads. Each maximum product
# publishes one step per cycle, so nearest-now captures that cycle's frame.
L4_MOSAIC_TARGETS: tuple[str, ...] = (
    "comp_ref", "comp_now", "water_depth",
    "water_level", "max_water_depth", "max_water_level")
# Checks whose alarms are record-only for their first days on a deployment,
# counted from each check's first stored run (Joseph, 2026-11-23: 14 days).
# Their QC thresholds were set for other products and have not been tuned on
# these three, so a run of false warnings must not reach anyone meanwhile.
RECORD_ONLY_TRIAL_CHECKS: frozenset[str] = frozenset({
    "layer4.mosaic.water_level", "layer4.mosaic.max_water_depth",
    "layer4.mosaic.max_water_level"})
RECORD_ONLY_TRIAL_DAYS: int = 14

# The moment L4 inspects on a radar. Reflectivity is the one every radar in
# both networks publishes, and the one the map opens on.
L4_MOMENT: str = "Reflectivity"

# ---------------------------------------------------------------------------
# Composite INPUT staging (`recentfiles`)
# ---------------------------------------------------------------------------
#
# The directory the composite actually reads, confirmed by the composite owner on
# 2026-10-12: "I read all volume files, for every radar (NEXRAD, X-band, and
# the C-band SSCB), from the QPE staging root/PRODUCTS/Radar_processed/
# recentfiles". the staging scripts stage volumes here; the composite reads
# nothing else.
#
# === Why this needs its own check, and what it is NOT ===
#
# Three stages, and until now only the ends were watched:
#
#     DROPS dated tree   <- layer2.backend.<radar>   (LB2, arrival)
#     recentfiles/<DIR>  <- NOTHING
#     composite output   <- layer3.composite.<radar> (LB3, participation)
#
# The conjunction this check exists to catch -- staging EMPTY while arrival
# reads healthy -- has been observed once, on NEXRAD (below). It has NOT been
# observed on XSCW, though this comment asserted it and marked it [M] until
# 2026-10-12: the staging emptiness was measured on 10-12 and the LB2 pass
# ("newest volume 0.5 min ago") on 10-08, four days earlier, and splicing two
# readings that far apart manufactured a conjunction nobody ever saw.
# Re-measured 19:32Z 10-12, XSCW is simply DOWN -- radarca declares DOWN with
# obs=0, the newest sweep aqpi.scwa-20261012-090852 stopped at 09:08Z, LB2
# fails at 623.7 min -- and an empty staging directory is the ordinary
# downstream consequence, reported correctly at every stage. A stale PASS is
# more dangerous than a stale FAIL: a stale fail makes you look at the thing,
# a stale pass makes you look away from it and invent a cause elsewhere. [M]
#
# They are not merely different PATHS — they hold different OBJECTS, and that
# is load-bearing for anyone reading both numbers:
#
#     dated tree   aqpi.swyr-20261012-011918_4317_21_3.5_PPI.netcdf.gz
#                  one PPI SWEEP at one elevation
#     recentfiles  XSWR_volume_20261008-222259_drops.nc
#                  an assembled VOLUME (the run log reports #sweeps = 4)
#
# So LB2's freshness and this check's freshness are not two views of one
# quantity, cannot be reconciled, and must not be used to sanity-check each
# other -- a discrepancy between them is structural, not a fault. What it does
# NOT license is locating a break: reading "sweeps present, volumes absent" as
# "the assembly step is broken" needs both readings to come from the same
# moment, and the XSCW argument for exactly that did not. Site codes differ too
# (`swyr` dated, `XSWR` staged), so nothing can join the two trees by name
# either. [M] 2026-10-12
#
# The one measured case, and the reason this check ships: it would have caught
# the NEXRAD outage on its first tick. The composite owner reports
# the KBBX/KDAX/KMUX feeds stopped when the main archive was rebooted on 2026-09-17 and did
# not restart until ~2026-10-06 00Z, and their recentfiles trees held zero
# files throughout. Eighteen days, found by eye.
# === THIS IS NOT UNDER backend_root, AND ASSUMING IT WAS SHIPPED A DECOY ===
#
# The staging tree is on the secondary archive: the composite owner gave the path as
# the QPE staging root/PRODUCTS/Radar_processed/recentfiles. v0.8.0
# resolved it relative to SETTINGS.backend_root, which on the AQPI deployment is the main archive
# tree `backend_root`. That path EXISTS and is not empty:
#
#   the main archive/.../PRODUCTS/Radar_processed/recentfiles/
#     KBBX KDAX KMUX XEBY XSCR XSCV XSCW XSWR    20 files each
#     newest file 202-207 days old (March 2026); no SSCB at all
#
# Right names, right filename conventions, believable counts, abandoned in
# March. So eight checks reported PASS against a dead tree and CBAND reported
# an error only because the dead tree never had an SSCB — the one FAILING row
# was the only true one. [M] 2026-10-12
#
# Hence its own root with NO DEFAULT. Unset means the staging checks do not
# register at all, which is a stated absence; a backend_root-relative default
# is what turned "we cannot see this tree" into nine confident verdicts about
# the wrong one. Same reasoning as DROPS_TREE being empty on xqpi rather than
# inherited, and the same reason CBAND has SENTINEL_SSCB_ROOT: a tree on a
# different share needs its own setting, not an assumption.
# The HOST-side subpath, for pointing the bind mount at. NOT joined by any
# code: SETTINGS.recentfiles_root IS the recentfiles directory, so the check
# appends only the per-radar directory name.
#
# It used to be joined, and the join is what made the setting's name a lie — a
# variable called RECENTFILES_ROOT that had to point two levels ABOVE
# recentfiles. The value was then prescribed from the name rather than from the
# code that consumed it, which produced
# `/recentfiles/PRODUCTS/Radar_processed/recentfiles/KBBX` on all nine rows.
# Anyone would make that mistake; the name invited it.
#
# Dropping the join also lets the mount be the recentfiles subtree alone.
# Joining it here forced the only workable mount to be the WHOLE aqpiqpedev
# project read-only, which is wider than this check needs.
COMPOSITE_INPUT_HOST_SUBPATH: str = "PRODUCTS/Radar_processed/recentfiles"

# Radar id -> staging directory. NINE, not six: the composite's input set is
# not the set of radars this profile monitors for arrival. The three NEXRAD
# sites have no DROPS tree and no LB2 check, and are watched HERE or nowhere.
COMPOSITE_INPUT_DIR: dict[str, str] = {
    "XEBY":  "XEBY",
    "XSCR":  "XSCR",
    "XSCV":  "XSCV",
    "XSCW":  "XSCW",
    "XSWR":  "XSWR",
    "CBAND": "SSCB",
    "KBBX":  "KBBX",
    "KDAX":  "KDAX",
    "KMUX":  "KMUX",
}

# ONE PERMISSIVE PATTERN, searched rather than anchored — the opposite choice
# from RAW_VOLUME_TS_RE, and deliberately so. Three naming conventions share
# this tree: [M] 2026-10-12
#
#     XSWR_volume_20261008-222259_drops.nc     X-band   (hyphen)
#     cfrad_KBBX_20261008_221543_drops.nc      NEXRAD   (underscore)
#     AQPI.SSCB_20261008_222357_drops.nc       C-band   (underscore)
#
# An anchored per-radar pattern here would repeat the CBAND failure recorded in
# layer2_backend_radar: one shared anchored pattern matched 0 of 295 CBAND
# files and the check rendered a directory holding 295 current files as "no
# data directory for the current UTC day". What makes that failure dangerous is
# not the pattern — it is reporting OUR blindness as the SUBJECT'S outage. So
# the protection here is not a cleverer regex: the check reports "directory has
# entries but none parse" as an ERROR naming this pattern, never as "nothing
# staged". See Layer3InputStagingCheck.
COMPOSITE_INPUT_TS_RE: str = r"(\d{8})[-_](\d{6})"

# How much history this tree holds. The composite owner: "I think the last hour of data is
# retained"; measured 2026-10-12, oldest file 0.9-1.0 h in every populated
# directory. [M]
#
# TWO CONSEQUENCES, both load-bearing for any check reading this tree:
#
#   1. A look-back beyond this finds nothing and MUST NOT be read as
#      staleness. That is the same conflation the LB2 rollover fix removed,
#      in a different directory — and the look-back helper is the wrong tool
#      here, because here the absence of old files is the design.
#   2. "Empty" is a TERMINAL state, not an age. Once staging stops, the
#      evidence ages out inside the hour, so this check cannot distinguish
#      "stopped 70 minutes ago" from "stopped three days ago" and must not
#      phrase its summary as though it could. This is the opposite of LB2's
#      dated tree, where the history persists and the age is real.
COMPOSITE_INPUT_RETENTION_S: int = 3_600

# NO BAND. None means the staged-age sub-check is not assessed at all: the age
# is recorded in the payload and the metric, and no verdict is formed from it.
#
# This shipped as 900 s for about an hour, described as "a ceiling, not a
# characterisation". It was measured the same afternoon and it was wrong, in
# both of the ways this file has now been wrong three times. [M] 2026-10-12,
# ten ticks at 30 s:
#
#   class    radars                 newest-declared age, max
#   X-band   XSWR, XSCR, XEBY               323-440 s
#   C-band   SSCB                               516 s
#   NEXRAD   KBBX, KDAX, KMUX               826-855 s
#
#   1. TOO TIGHT. 900 s leaves 45 s of headroom over the worst thing observed
#      in a five-minute window, so the three NEXRAD sites warn routinely — and
#      alerts.yaml routes `stage: LB3` to the standard policy with hourly
#      repeats, so that is three recurring PAGES, not dashboard noise.
#   2. WRONG SHAPE. One uniform number across three delivery mechanisms,
#      reproducing in a brand-new check exactly the per-class error recorded
#      above at COMPOSITE_CONTRIB_FAIL_S. NEXRAD arrives in bursts over LDM;
#      KDAX went from 16 to 18 files in one tick with its newest declared age
#      dropping from 826 s to 435 s.
#
# The replacement must be per class and must come from hours, not minutes: ten
# ticks cannot bound a bursty tail. Until then there is no number here, because
# a threshold nobody can justify is worse than no threshold — that is the whole
# lesson of the two constants above, and writing a third guess while recording
# why the first two were guesses would be remarkable.
#
# Setting this (here or in the admin panel) switches the sub-check on, so the
# mechanism is live and waiting for a number rather than absent.
COMPOSITE_INPUT_STALE_WARN_S: int | None = None


if SETTINGS.profile == "xqpi":
    from .profiles import xqpi as _xqpi       # noqa: E402

    PRODUCTS = _xqpi.PRODUCTS
    RADAR_FOLDER = _xqpi.RADAR_FOLDER
    RADAR_SILENT_FAIL_S = _xqpi.RADAR_SILENT_FAIL_S
    BACKEND_SOURCE = (_xqpi.SOURCE_TAG, _xqpi.SOURCE_LABEL)
    PRODUCT_IMAGES_PREFIX = _xqpi.PRODUCT_IMAGES_PREFIX
    RADAR_DATED_TREE = _xqpi.RADAR_DATED_TREE
    LB1_FRESHNESS = _xqpi.LB1_FRESHNESS
    LB2_FRESHNESS = _xqpi.LB2_FRESHNESS
    COSMOS_PRODUCTS = _xqpi.COSMOS_PRODUCTS
    STREAM_FORECAST_FILE = _xqpi.STREAM_FORECAST_FILE
    STREAM_OBSERVED_FILE = _xqpi.STREAM_OBSERVED_FILE
    RAW_VOLUME_TS_RE = _xqpi.RAW_VOLUME_TS_RE
    COMPOSITE_EXPECTED_RADARS = _xqpi.COMPOSITE_EXPECTED_RADARS
    COMPOSITE_RECEIPT_ALT = _xqpi.COMPOSITE_RECEIPT_ALT
    COMPOSITE_RUN_LOG_DIR = _xqpi.COMPOSITE_RUN_LOG_DIR
    COMPOSITE_PRODUCT = _xqpi.COMPOSITE_PRODUCT
    COMPOSITE_FILE_SETS = _xqpi.COMPOSITE_FILE_SETS
    DROPS_TREE = _xqpi.DROPS_TREE
    COMPOSITE_INPUT_DIR = _xqpi.COMPOSITE_INPUT_DIR
    SITE_NAME = _xqpi.SITE_NAME
    DATA_SOURCE = _xqpi.DATA_SOURCE
    RADAR_META_OVERRIDE = _xqpi.RADAR_META
    HOME_VIEW = _xqpi.HOME_VIEW
    MAP_OVERLAYS = _xqpi.MAP_OVERLAYS
    COMP_EXTENT = _xqpi.COMP_EXTENT
    COMP_EXTENT_PROVISIONAL = _xqpi.COMP_EXTENT_PROVISIONAL
    PRODUCT_LABELS = _xqpi.PRODUCT_LABELS
    RADAR_PLOTS_TREE = _xqpi.RADAR_PLOTS_TREE
    RADAR_PLOTS_NAME = _xqpi.RADAR_PLOTS_NAME
    RADAR_PLOTS_TS_RE = _xqpi.RADAR_PLOTS_TS_RE
    RADAR_PLOTS_TS_FMT = _xqpi.RADAR_PLOTS_TS_FMT
    NEXRAD_SITES = _xqpi.NEXRAD_SITES
    NEXRAD_RADARS = _xqpi.NEXRAD_RADARS
    TILT_TREE = _xqpi.TILT_TREE
    MOMENT_TO_PREFIX_DEFAULT = _xqpi.MOMENT_TO_PREFIX
    X_MOMENTS = list(_xqpi.MOMENT_TO_PREFIX)
    L4_XBAND_TARGETS = _xqpi.L4_XBAND_TARGETS
    L4_MOSAIC_TARGETS = _xqpi.L4_MOSAIC_TARGETS
    RECORD_ONLY_TRIAL_CHECKS = _xqpi.RECORD_ONLY_TRIAL_CHECKS
    HAS_RADARCA = False
    HAS_DISPLAY_SERVERS = False
if SETTINGS.profile not in ("aqpi", "xqpi"):
    # Fail loudly. A typo here would otherwise start a Sentinel that silently
    # monitors the wrong radar network, which is worse than not starting.
    raise ValueError(
        f"unknown SENTINEL_PROFILE {SETTINGS.profile!r} — expected 'aqpi' or 'xqpi'"
    )
if HAS_RADARCA and not SETTINGS.radarca_enabled:
    if SETTINGS.backend_root is None:
        raise ValueError(
            "SENTINEL_RADARCA_ENABLED=0 needs SENTINEL_BACKEND_ROOT: without the mounted "
            "archive, radarca is the only source of products and radar images"
        )
    HAS_RADARCA = False

# The source line follows the mount, because the profile constant alone is a
# claim about a deployment it cannot see. The AQPI deployment sets SENTINEL_BACKEND_ROOT,
# so fs_products serves every product manifest, every product frame and every
# X-band moment frame off the main archive and the HTTP origin is left with the stream gauges.
# The navbar and the mobile more-page still credited radarca for all of it.
#
# Both names when both are read, the mount first because it carries almost
# everything. A deployment with no mount keeps the profile's own answer, which
# is what the test deployment runs on. XQPI has no HTTP origin, so its
# DATA_SOURCE is the tree's path and the label goes in front of that. The
# label used to be written into XQPI's string, where the name scrub turned it
# into a role phrase the operator could not change.

# Last word on the source labels, after the profile block above has set its
# own. A deployment names its trees here rather than in source, so the public
# repo carries roles and the operator still reads the name they know.
_tag = os.environ.get("SENTINEL_SOURCE_TAG", "").strip()
_label = os.environ.get("SENTINEL_SOURCE_LABEL", "").strip()
if _tag or _label:
    BACKEND_SOURCE = (_tag or BACKEND_SOURCE[0], _label or BACKEND_SOURCE[1])
_sscb_tag = os.environ.get("SENTINEL_SSCB_SOURCE_TAG", "").strip()
_sscb_label = os.environ.get("SENTINEL_SSCB_SOURCE_LABEL", "").strip()
if _sscb_tag or _sscb_label:
    SPECIAL_TREE_SOURCE = (_sscb_tag or SPECIAL_TREE_SOURCE[0],
                           _sscb_label or SPECIAL_TREE_SOURCE[1])

if HAS_DISPLAY_SERVERS and not HAS_RADARCA:
    DATA_SOURCE = BACKEND_SOURCE[1]
elif SETTINGS.backend_root:
    DATA_SOURCE = f"{BACKEND_SOURCE[1]} · {DATA_SOURCE}"

if COMPOSITE_PRODUCT not in PRODUCTS:
    # A product id the rail will never find, so the composite's participation
    # row would be dropped without a word. Caught at import, where it is a
    # config error, rather than as a quietly missing row on one rail.
    raise ValueError(
        f"COMPOSITE_PRODUCT {COMPOSITE_PRODUCT!r} is not in PRODUCTS for "
        f"profile {SETTINGS.profile!r}; expected one of {sorted(PRODUCTS)}"
    )


if LB2_FRESHNESS == "filename":
    # A radar with no pattern would raise inside every check run, once per
    # cycle, reported as a broken mount. Catch it at import instead: this is a
    # config error and it cannot be anything else.
    _missing = sorted(set(RADAR_FOLDER) - set(RAW_VOLUME_TS_RE))
    if _missing:
        raise ValueError(
            f"LB2_FRESHNESS='filename' but RAW_VOLUME_TS_RE has no pattern "
            f"for {_missing} — every radar in RADAR_FOLDER needs one"
        )
    # Compile here too, for a reason beyond catching typos early: a malformed
    # pattern fails at RUN time inside every radar check at once, since they
    # all read the same config. The fleet correlation check downstream counts
    # simultaneous unreadable radars as evidence of a systemic infrastructure
    # event — so a single bad character here would be diagnosed as an outage
    # across the whole fleet. It must not be possible to reach that state from
    # a running process.
    import re as _re
    for _rid, _pat in sorted(RAW_VOLUME_TS_RE.items()):
        try:
            _c = _re.compile(_pat)
        except _re.error as _e:
            raise ValueError(
                f"RAW_VOLUME_TS_RE[{_rid!r}] is not a valid pattern: {_e}"
            ) from None
        if _c.groups != 2:
            raise ValueError(
                f"RAW_VOLUME_TS_RE[{_rid!r}] captures {_c.groups} group(s); "
                f"needs exactly 2 (YYYYMMDD, HHMMSS)"
            )
    del _re, _rid, _pat, _c


# A radar in the expected set that Sentinel does not monitor ANYWHERE cannot be
# judged: its participation would be asserted against nothing, and its
# contribution age would be banded by a figure characterised for a different
# population.
#
# Two ways to be monitored, not one. RADAR_FOLDER means this profile watches
# the radar's arrival in the DROPS tree (LB2). COMPOSITE_INPUT_DIR means it
# watches what is staged for the composite (layer3.input). NEXRAD has only the
# second, and that is sufficient to put it in the expected set — what it is NOT
# sufficient for is a contribution band, which _contrib_bands withholds for
# exactly these radars rather than letting them inherit the X-band one.
_monitored = set(RADAR_FOLDER) | set(COMPOSITE_INPUT_DIR)
_unmonitored = sorted(set(COMPOSITE_EXPECTED_RADARS) - _monitored)
if _unmonitored:
    raise ValueError(
        f"COMPOSITE_EXPECTED_RADARS names {_unmonitored}, which are in neither "
        f"RADAR_FOLDER nor COMPOSITE_INPUT_DIR — participation can only be "
        f"judged for a radar this profile monitors somewhere"
    )
# Two radars mapping to one receipt directory would make both read the same
# contribution and agree forever, which looks like health.
_dupes = sorted({d for d in COMPOSITE_EXPECTED_RADARS.values()
                 if list(COMPOSITE_EXPECTED_RADARS.values()).count(d) > 1})
if _dupes:
    raise ValueError(
        f"COMPOSITE_EXPECTED_RADARS maps more than one radar to {_dupes} — "
        f"the receipt directory must identify exactly one radar"
    )
del _monitored, _unmonitored, _dupes

# Two radars staging into one directory would make both checks read the same
# files and agree forever, which looks like health. Same hazard as the receipt
# directory guard above, same reason.
_in_dupes = sorted({d for d in COMPOSITE_INPUT_DIR.values()
                    if list(COMPOSITE_INPUT_DIR.values()).count(d) > 1})
if _in_dupes:
    raise ValueError(
        f"COMPOSITE_INPUT_DIR maps more than one radar to {_in_dupes} — a "
        f"staging directory must identify exactly one radar"
    )
# The two dicts must agree about any radar they both name. They are different
# QUESTIONS — one is where the composite's receipt reports a radar, the other
# is where its input is staged — so they stay separate tables, and today they
# happen to give the same answer for every shared key. If that ever stops being
# true it will be because somebody edited one of them, and a monitoring system
# that reads two names for one radar reports on whichever it reached first.
#
# CBAND is the only radar where either name differs from the id (SSCB), which
# is exactly the case a reader checks by eye and gets wrong: it is also the one
# radar whose raw tree is on a separate mount, so "CBAND is special here" is
# true in three places for three different reasons.
_disagree = sorted(r for r in set(COMPOSITE_INPUT_DIR) & set(COMPOSITE_EXPECTED_RADARS)
                   if COMPOSITE_INPUT_DIR[r] != COMPOSITE_EXPECTED_RADARS[r])
if _disagree:
    raise ValueError(
        f"COMPOSITE_INPUT_DIR and COMPOSITE_EXPECTED_RADARS disagree about "
        f"{_disagree} — one radar, two directory names"
    )
del _in_dupes, _disagree

# On where the cycle manifest checks are registered: a deployment that mounts
# the main archive and runs CoSMoS (not XQPI, whose COSMOS_PRODUCTS is empty).
# SENTINEL_COSMOS_SKILL_ENABLED=0 is the operator's switch for it.
COSMOS_SKILL_ENABLED: bool = bool(
    SETTINGS.backend_root
    and COSMOS_PRODUCTS
    and os.environ.get("SENTINEL_COSMOS_SKILL_ENABLED", "1").strip().lower()
    not in ("0", "false", "no", "off")
)

# Needs the main archive mounted, and a profile that names composites to count.
COMPOSITE_COUNT_ENABLED: bool = bool(SETTINGS.backend_root and COMPOSITE_FILE_SETS)

# Needs the image archive, and a profile with cameras on its map (backend/camera_archive/).
CAMERA_ARCHIVE_ENABLED: bool = (
    SETTINGS.camera_archive_enabled and SETTINGS.archive_enabled and "cameras" in MAP_OVERLAYS
)
# The forecast office for the cameras' area. Days with one of its flood alerts are kept for good.
CAMERA_ALERT_OFFICE: str = "NWS San Francisco CA"

# The servers that push their vitals here, and what was wrong with the setting. Empty on a
# deployment that receives none, which then has neither the routes nor the checks. A bad entry is
# logged and left out, so a typo never stops the stack.
VITALS_SERVERS, VITALS_PROBLEMS = parse_servers(os.environ.get("SENTINEL_VITALS_SERVERS", ""))
VITALS_CHECK_PREFIX: str = "servers.vitals."
for _problem in VITALS_PROBLEMS:
    logging.getLogger(__name__).error("SENTINEL_VITALS_SERVERS: %s", _problem)
# On the same 14 days without notices as the trial checks above, while the normal range of the
# servers is learned (Joseph, 2026-12-30).
RECORD_ONLY_TRIAL_CHECKS |= {f"{VITALS_CHECK_PREFIX}{_s.number}" for _s in VITALS_SERVERS}
