"""Daily activity digest — one row per radar and per product.

Answers the question an operator actually has in the morning: *how did each
radar do yesterday, and does anything need me today?* That is deliberately
NOT the question "what alarms fired", and the difference is not cosmetic.

An alarm-centric summary of 2026-09-05 would have opened with "nothing needs
attention": every open alarm was acknowledged. Meanwhile XSWR had been offline
for a continuous 9 h 14 m — 58% availability for the day — and had no open
alarm at report time. Organizing by subject surfaces it; organizing by alarm
hides it. For the same reason an acknowledgment never removes anything from
this report: an ack means "a human has seen it", not "it stopped happening".

=== Load-bearing: three ways this report could quietly lie ===

1. AVAILABILITY MUST EXCLUDE RUNS WE COULD NOT JUDGE. Cascade-demoted skips
   mean "we declined to form an opinion", not "healthy" — the same conflation
   that closed alarms on demoted skips and painted timeline cells green. They
   come out of the denominator, and the share excluded is disclosed on the
   report so a high number can be read with the right confidence.

2. RUN COUNTS ARE NOT DURATIONS. "273 failed checks" tells an operator
   nothing, and calling them "missed scans" would be simply wrong — a failed
   check is not a missed scan. Outages are measured as wall-clock spans, from
   the first bad run to the run that ended the outage.

3. A SINGLE BAD RUN IS NOT AN OUTAGE. Grouping consecutive bad runs into
   episodes and counting them makes XSCV look like it had 19 outages on a day
   it was fine: they were 19 isolated one-run blips totalling zero minutes.
   Reporting that as "19 outages" is precisely the crying-wolf failure this
   system exists to avoid, so sustained outages (2+ consecutive runs) and
   momentary blips are counted and described separately.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from .alarms.suppression import INCONCLUSIVE_SKIP_REASONS
from .config import COMPOSITE_COUNT_ENABLED, HAS_RADARCA, SETTINGS, VITALS_CHECK_PREFIX

log = logging.getLogger(__name__)

SETTINGS_KEY = "digest"

# Verdicts carry Sentinel's internal vocabulary. The report never prints them:
# an operator should not have to learn "GHOST_UP" to read their morning email.
# These phrasings match the glosses already used in docs/04-faq.md so the
# report, the app and the docs describe the same event the same way.
VERDICT_PLAIN = {
    "CONFIRMED_DOWN":     "offline — the source reported it too",
    "GHOST_UP":           "reported online but sent nothing",
    "STUCK_DOWN_FLAG":    "sending data while still flagged offline",
    "OBSERVED_API_ERROR": "couldn't be checked",
}
# The one an operator must not miss: the source claims the radar is fine while
# no data arrives, so nothing else in the chain will report it.
SILENT_FAILURE = "GHOST_UP"

# What the report is about: the three verdicts that say something about the
# monitored thing. `error` says our probe failed and `skip` says we declined to
# judge — both are facts about Sentinel, not about the radar network, and this
# report goes to people who want to know whether the network is working.
#
# They are EXCLUDED, not hidden. Every figure below is computed over
# REPORTED_STATUSES only, and the count of everything left out is carried on
# the report itself. That disclosure is load-bearing: without it a window where
# Sentinel could see nothing would render as a window where nothing was wrong,
# which is the exact mistake this codebase has now made three times — closing
# alarms on demoted skips, painting skips green on the timeline, and painting
# errors green above them. Dropping a status from a report is fine; dropping it
# silently is not.
REPORTED_STATUSES = ("pass", "warn", "fail")
EXCLUDED_STATUSES = ("error", "skip")

# ---------------------------------------------------------------------------
# Which signal a subject is reported from
# ---------------------------------------------------------------------------
#
# Every radar and product can be observed two independent ways: the `L*`
# stages ask the radarca display tier what it believes, and the `LB*` stages
# read the published files off both archives and owe the web tier nothing. Until
# now the report only ever used the first, because it predates the backend
# tier existing.
#
#   frontend   what radarca says            layer2.radar.* / layer1.product.*
#   backend    what the filesystem says     layer2.backend.* / layer1.backend.*
#   combined   the WORSE of the two, per timestep
#
# "backend" for a radar means LB2 — arrival — and deliberately not LB3. LB2
# answers the same question the frontend answers (is this radar delivering),
# just from the other side, which is what makes the three modes comparable.
# LB3 asks whether a radar reached the composite, which is a different
# question; folding it in would make a radar that arrives perfectly but is
# dropped from the composite read as partly unavailable.
SOURCES = ("frontend", "backend", "combined")

_FAMILIES: dict[str, dict[str, tuple[str, ...]]] = {
    "radar": {
        "frontend": ("layer2.radar.",),
        "backend":  ("layer2.backend.",),
        "combined": ("layer2.radar.", "layer2.backend."),
    },
    "product": {
        "frontend": ("layer1.product.",),
        "backend":  ("layer1.backend.",),
        "combined": ("layer1.product.", "layer1.backend."),
    },
}

# Check ids that sit under a family prefix but are not a subject of that
# family. `layer2.backend.fleet` is a correlation verdict about the whole
# fleet, not a radar — left in, it would appear as a radar called "fleet" with
# its own availability row. The home rail excludes it for the same reason.
_NOT_SUBJECTS = frozenset({"layer2.backend.fleet", "layer2.xband.fleet"})

# Left out of the report's run totals too. No subject is built from these
# checks. The echo checks' trial skips would lower the conclusive share, and the
# servers' runs would raise it with minutes that say nothing about the radars.
_UNREPORTED_PREFIXES = ("layer3.echo.", VITALS_CHECK_PREFIX)

# Timestep for the combined view, in seconds.
#
# The two tiers do not share a clock: L2 runs at 120 s, LB2 at 60 s, and the
# product checks vary. So "the worse of the two at each timestep" needs a
# timestep defined, and 60 s is the finest cadence any check runs at — fine
# enough that a bin almost never holds two runs of the same check, coarse
# enough that the two tiers' runs for one subject land together.
#
# Consequence worth knowing when reading the numbers: for a combined subject
# the availability denominator counts TIMESTEPS, not runs. "98%" means the
# worse of the two readings was healthy in 98% of the minutes that had any
# reading at all. For a single-source subject nothing is binned and the
# denominator is runs, exactly as before.
COMBINE_BIN_S = 60

_DEFAULT_SOURCE = "frontend" if HAS_RADARCA else "backend"

DEFAULTS: dict[str, Any] = {
    "enabled":    False,
    "recipients": [],
    "hour":       7,                    # local hour in `tz`
    "tz":         "America/Denver",
    "products":   True,
    # Per-kind fallback for any subject with no explicit entry below.
    #
    # Profile-derived, because "frontend" is not a meaningful default on a
    # deployment with no display tier. On xqpi there are no `layer2.radar.*`
    # checks at all, so a hard-coded frontend default would resolve every
    # radar to a family with no rows and mail out an empty report — and a
    # report that is empty because of a config default rather than because
    # nothing happened is the quietest kind of failure this module has. Keyed
    # on the capability flag, not the profile name, so a third profile has to
    # answer the question. See config.HAS_RADARCA.
    # What the report calls itself, in the subject line and at the top of
    # the page. Empty means the deployment's own name, worked out by
    # `report_title`. Three places carried the literal "AQPI Sentinel",
    # so the XQPI deployment mailed a daily report about a network it
    # does not watch, under another project's name, to people who work
    # on both.
    "title":      "",
    "default_source": {"radar": _DEFAULT_SOURCE, "product": _DEFAULT_SOURCE},
    # Per-subject overrides, keyed "<kind>:<key>" — e.g. "radar:XEBY".
    #
    # Absence means "use the default and SHOW it". That direction is
    # deliberate: an opt-in list would silently drop a newly added radar from
    # the report, which is the same failure as an expected-set that has to be
    # edited by hand every time the network changes. A subject is only hidden
    # by an explicit {"show": false}.
    "subjects":   {},
}

# The per-tier NOTIFICATION gate is deliberately not here, though the admin
# page presents the two controls side by side. It lives in its own settings
# key — see alarms/tiers.py for why: this blob is a reporting config, and an
# alerting gate inside it would mean that turning the morning email off
# changed who gets paged at 03:00.


def offered_sources() -> tuple[str, ...]:
    """Return the signals this deployment can report from."""
    return SOURCES if HAS_RADARCA else ("backend",)


def usable_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Point every saved signal at one this deployment still has.

    Settings saved while radarca was read name it. Without it those rows would
    have no data, so they come from the files instead. This changes no saved
    setting, so the old choices return with radarca, unless someone saves the
    admin page in between.

    Args:
        cfg: The settings, as stored.

    Returns:
        A copy to report from and to show in the admin page.
    """
    if HAS_RADARCA:
        return cfg
    subjects = {
        name: {k: v for k, v in entry.items() if k != "source"}
        for name, entry in (cfg.get("subjects") or {}).items()
        if isinstance(entry, dict)
    }
    return {
        **cfg,
        "default_source": dict.fromkeys(_FAMILIES, "backend"),
        "subjects": {name: entry for name, entry in subjects.items() if entry},
    }


def evidence_check_id(kind: str, row: dict[str, Any]) -> str:
    """Return the check whose history backs one row of the report.

    Args:
        kind: "radar" or "product".
        row: A computed row, with its key and the signal it was built from.

    Returns:
        The check's id. A row built from both signals links to radarca's check.
    """
    source = str(row.get("source") or _DEFAULT_SOURCE)
    return f"{_FAMILIES[kind][source][0]}{row['key']}"


def subject_source(cfg: dict[str, Any], kind: str, key: str) -> str:
    """Return the signal this subject is reported from."""
    cfg = usable_config(cfg)
    ent = (cfg.get("subjects") or {}).get(f"{kind}:{key}") or {}
    src = ent.get("source") or (cfg.get("default_source") or {}).get(kind)
    return str(src) if src in SOURCES else _DEFAULT_SOURCE


def subject_shown(cfg: dict, kind: str, key: str) -> bool:
    """False only when something explicitly hid it. See DEFAULTS["subjects"]."""
    ent = (cfg.get("subjects") or {}).get(f"{kind}:{key}") or {}
    return bool(ent.get("show", True))


def registry_subjects(kind: str) -> list[dict]:
    """Every subject of this kind this deployment registers, and on which tiers.

    The CONFIGURATION surface, which is a different question from what the
    report covers. compute() reads its universe from the window — a radar
    decommissioned last month should not appear in today's report with an
    empty row — but the admin picker has to list a radar that has not reported
    yet, or it cannot be configured before it starts.

    Read from the registry rather than from a list, so a profile that declines
    the radarca checks (registry.DECLINED, see config.HAS_RADARCA) shows those
    subjects as backend-only instead of offering a source with nothing behind
    it. Each entry says which tiers exist for that subject; a `source` the UI
    offers for a tier that is not registered would resolve to a family with no
    rows, which reads as "no data" rather than as a misconfiguration.
    """
    from .registry import CHECKS
    fams = _FAMILIES[kind]
    out: dict[str, dict] = {}
    for cid in CHECKS:
        if cid in _NOT_SUBJECTS:
            continue
        for source in ("frontend", "backend"):
            pre = fams[source][0]
            if not cid.startswith(pre):
                continue
            key = cid[len(pre):]
            ent = out.setdefault(key, {
                "key": key, "kind": kind, "name": subject_name(kind, key),
                "frontend": False, "backend": False,
            })
            ent[source] = True
    return sorted(out.values(), key=lambda d: d["key"])


def _prefix_re(prefixes: tuple[str, ...]) -> str:
    """Anchored alternation that strips whichever family prefix matched.

    The prefixes are this module's own constants, so the only metacharacter
    that can appear is the dot — escaped so `layer2.radar.` cannot match
    `layer2xradarx`.
    """
    return "^(" + "|".join(p.replace(".", r"\.") for p in prefixes) + ")"


@dataclass
class Subject:
    """One radar or product row."""
    key: str
    label: str
    judged: int = 0                 # runs with a pass / warn / fail verdict
    passed: int = 0
    excluded: int = 0               # error + skip — see EXCLUDED_STATUSES
    outages: list[dict] = field(default_factory=list)   # sustained, 2+ runs
    blips: int = 0                  # isolated single-run failures
    blip_seconds: float = 0.0
    degraded: list[dict] = field(default_factory=list)  # sustained `warn`
    degraded_blips: int = 0
    # Sub-check names seen failing / warning, so the description can say WHICH
    # condition occurred instead of guessing. Empty for radars, which do not
    # emit a sub_status map.
    fail_subs: set[str] = field(default_factory=set)
    warn_subs: set[str] = field(default_factory=set)
    # The first episode in the window, kept so it can be re-labelled once we
    # know whether it was already running when the window opened.
    _boundary: dict | None = None
    verdicts: dict[str, int] = field(default_factory=dict)
    buckets: list[float | None] = field(default_factory=list)

    @property
    def availability(self) -> float | None:
        if not self.judged:
            return None
        return 100.0 * self.passed / self.judged

    @property
    def offline_seconds(self) -> float:
        return sum(o["seconds"] for o in self.outages)

    @property
    def degraded_seconds(self) -> float:
        return sum(o["seconds"] for o in self.degraded)

    @property
    def silent_failures(self) -> int:
        return self.verdicts.get(SILENT_FAILURE, 0)


# What each sub-check means in the words an operator would use. Anything not
# listed falls through to its raw key, which is ugly but never wrong — the
# failure mode this replaces was a confident word for the wrong condition.
_SUB_LABELS = {
    "A_api_up":       "API down",
    "B_nonempty":     "empty manifest",
    "B_schema":       "malformed manifest",
    "C_freshness":    "stale",
    "D_cadence":      "irregular cadence",
    "E_step_count":   "short manifest",
    "F_image_exists": "image missing",
    "G_image_size":   "image undersized",
    "H_image_hash":   "image unchanged",
    "parity":         "manifest ordering",
}


def _name_subs(keys: set[str], limit: int = 2) -> str:
    """Join sub-check names, worst-known-first, truncating politely."""
    names = [_SUB_LABELS.get(k, k) for k in sorted(keys)]
    if not names:
        return ""
    if len(names) <= limit:
        return " + ".join(names)
    return f"{' + '.join(names[:limit])} +{len(names) - limit} more"


def _truncation_note(sub: "Subject") -> str:
    """One clause saying the window cut an episode short, or "".

    Only the FIRST episode of a subject can be truncated — a later one is by
    definition preceded by a run inside the window. `_subject_rows` marks it
    when the run immediately before the window opened was bad in the same
    way, and carries the last time the subject was known good.
    """
    ep = next((e for e in (*sub.outages, *sub.degraded) if e.get("truncated")),
              None)
    if ep is None:
        return ""
    began = ep.get("true_started")
    if began is None:
        return "already running when the window opened"
    # "last healthy", not "began": what we measured is the last run that
    # passed, and the first bad run is somewhere in the cadence interval
    # after it. Saying "began" would state as fact a time up to one interval
    # earlier than the truth, in a line whose entire purpose is to correct an
    # overstatement of precision.
    return f"last healthy {began:%H:%M} UTC {began:%m-%d}, before this window"


def _fmt_duration(seconds: float) -> str:
    s = int(round(seconds))
    if s < 60:
        return f"{s}s"
    h, m = divmod(s // 60, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def describe(sub: Subject, *, kind: str = "radar",
             chronic_since: datetime | None = None,
             now: datetime | None = None) -> str:
    """The 'what happened' sentence, in plain language.

    Ordered by what an operator needs first: a total loss, then a partial one,
    then degradation, then silent failures, then the all-clear. Never prints a
    verdict enum, and never reports a count where a duration is the honest
    unit.

    The final "nominal" is guarded. An earlier version reached it whenever
    there were no fail/error episodes — so `fcst_temp`, healthy in only 17% of
    its checks because the rest were `warn`, was described as nominal on a
    report that showed 16.7% beside it. A line that contradicts the number
    next to it is worse than no line, so anything short of healthy has to say
    something.
    """
    avail = sub.availability
    # "offline" is radar language; a forecast product is not offline, it has
    # no data.
    dead = "offline" if kind == "radar" else "no data"
    bits: list[str] = []

    if avail is not None and avail <= 0.5:
        line = f"{dead} the whole window"
        if chronic_since is not None and now is not None:
            days = max(1, int((now - chronic_since).total_seconds() // 86400))
            line += f" — day {days}"
        return line

    # An episode already running when the window opened is measured from the
    # window edge, not from where it started, so its duration is a floor and
    # has to be printed as one. On 2026-09-15 comp_now's 14h 06m stall (01:26
    # -> 15:32 UTC) was rendered "one outage, 2h 26m" because the window
    # opened at 13:05 and 13:05 -> 15:32 is 2h 26m; qpe_1hr's 11h 47m
    # empty-manifest outage was rendered "1h 04m" the same way. Both numbers
    # were arithmetically correct and told the reader something false.
    trunc = _truncation_note(sub)
    # The floor marker belongs only on the figure it actually qualifies: if
    # the clipped episode was an outage, the degradation total beside it is
    # still exact, and marking both would trade one imprecision for another.
    GE = "\u2265 "
    out_ge = GE if any(o.get("truncated") for o in sub.outages) else ""
    deg_ge = GE if any(d.get("truncated") for d in sub.degraded) else ""

    if sub.outages:
        total = _fmt_duration(sub.offline_seconds)
        if len(sub.outages) == 1:
            bits.append(f"one outage, {out_ge}{total}")
        else:
            worst = max(sub.outages, key=lambda o: o["seconds"])
            longest = _fmt_duration(worst["seconds"])
            long_ge = GE if worst.get("truncated") else ""
            bits.append(f"{dead} {out_ge}{total} across {len(sub.outages)} "
                        f"outages, longest {long_ge}{longest}")
    # Reported whether or not there was also a sustained outage. An earlier
    # version only mentioned blips when there were no outages, which left
    # CBAND described as "one outage, 5m" beside an availability of 97.5% —
    # the missing 31 minutes were isolated single-run failures the sentence
    # never accounted for. A description has to explain the number next to it.
    brief = sub.blips + sub.degraded_blips
    if brief:
        word = "also brief" if bits else "brief interruptions only"
        blip_s = max(0.0, sub.blip_seconds)
        secs = _fmt_duration(blip_s) if blip_s else None
        bits.append(f"{word}, {secs} total" if secs else
                    f"{word} ({brief} single check{'s' if brief != 1 else ''})")

    if sub.degraded:
        # Name the condition. This line used to hardcode "stale" for every
        # product warn episode regardless of which sub-check warned, so the
        # 2026-09-15 digest reported fcst_temp as "stale 2h 59m" when the
        # warns were parity defects and the data was five days AHEAD of wall
        # clock — the one thing in that report that was not merely imprecise
        # but untrue. Radars emit no sub_status map, so they keep the generic
        # word rather than gaining a wrong specific one.
        label = _name_subs(sub.warn_subs) or (
            "stale" if kind == "product" else "degraded")
        bits.append(f"{label} {deg_ge}{_fmt_duration(sub.degraded_seconds)}")

    n = sub.silent_failures
    if n:
        bits.append(f"{n} check{'s' if n != 1 else ''}: reported online but sent nothing")

    if trunc:
        bits.append(trunc)

    if bits:
        return " · ".join(bits)
    # Nothing episodic to report. Only claim "nominal" if the number agrees.
    if avail is None:
        # There are two ways to have no availability, and they are not the same
        # statement. Saying "no checks in window" when 1,440 of them ran and
        # every one errored would be the plainest possible false claim in a
        # report whose whole purpose is to be checkable.
        if sub.excluded:
            n = sub.excluded
            return (f"nothing conclusive — all {n:,} check{'s' if n != 1 else ''} "
                    f"errored or were skipped")
        return "no checks in window"
    if avail >= 99.5:
        return "nominal"
    return f"healthy in {avail:.0f}% of checks, no sustained outage"


async def _subject_rows(pool, since, until, prefixes: tuple[str, ...],
                        bin_s: int = 0) -> dict[str, Subject]:
    """Per-subject counts, outage episodes and verdict tallies in one pass.

    Partitions by SUBJECT KEY rather than by check_id, which is what lets one
    query serve all three sources. `layer2.radar.XEBY` and
    `layer2.backend.XEBY` both reduce to `XEBY`, so passing both prefixes
    gives one series per radar built from two tiers.

    `bin_s` collapses runs into fixed timesteps, taking the WORSE reading in
    each. It is only needed when more than one prefix is in play, because the
    two tiers do not share a clock. With `bin_s = 0` the timestep is the run's
    own timestamp, so the collapse groups one row at a time and this query is
    equivalent to the single-family version it replaces — the grouping is a
    no-op, not a behaviour change.
    """
    like_any = [p + "%" for p in prefixes]
    prefix_re = _prefix_re(prefixes)
    rows = await pool.fetch(
        """
        WITH raw AS (
            SELECT regexp_replace(check_id, $6, '') AS skey,
                   -- The timestep. See COMBINE_BIN_S; $7 = 0 means "the run
                   -- itself", which makes the collapse below a no-op.
                   CASE WHEN $7 > 0
                        THEN to_timestamp(
                               floor(extract(epoch from finished_at) / $7) * $7)
                        ELSE finished_at END                   AS ts,
                   finished_at, status, payload->>'reason' AS reason,
                   substring(summary from '→ ([A-Z_]+)') AS verdict,
                   -- Which sub-checks were unhappy on this run. Products
                   -- carry a sub_status map; radars do not, and get NULL,
                   -- which string_agg drops. See describe().
                   -- The ELSE arm matters: without it this expands the
                   -- sub_status map of every PASSING run too, which is ~95%
                   -- of the window and took compute() from 0.3s to 6s.
                   CASE
                     WHEN status = 'warn' THEN (
                       SELECT string_agg(e.key, ',' ORDER BY e.key)
                         FROM jsonb_each_text(
                                coalesce(payload->'sub_status', '{}'::jsonb)) e
                        WHERE e.value = 'warn')
                     WHEN status IN ('fail', 'error') THEN (
                       SELECT string_agg(e.key, ',' ORDER BY e.key)
                         FROM jsonb_each_text(
                                coalesce(payload->'sub_status', '{}'::jsonb)) e
                        WHERE e.value IN ('fail', 'error'))
                     ELSE NULL
                   END AS sub_names,
                   -- Three classes, not two. `warn` is neither healthy nor
                   -- an outage: for a radar it means the status flag is stale
                   -- while data flows, for a product it means stale data. It
                   -- lowers availability but calling it "offline" would be a
                   -- lie, so it gets its own episodes.
                   CASE WHEN status IN ('fail','error') THEN 2
                        WHEN status = 'warn' THEN 1 ELSE 0 END AS bad
            FROM check_runs
            WHERE check_id LIKE ANY($3::text[])
              AND NOT (check_id = ANY($5::text[]))
              AND finished_at > $1 AND finished_at <= $2
              AND status = ANY($4::text[])
        ),
        -- One row per (subject, timestep), carrying the WORSE of whatever
        -- readings landed in it. `bin_bad` is a window rather than a plain
        -- max() so the sub-check names can be filtered to the readings that
        -- actually set the verdict; aggregating all of them would attribute a
        -- healthy tier's sub-checks to an unhealthy timestep.
        marked AS (
            SELECT skey, ts, bad, status, sub_names,
                   max(bad) OVER (PARTITION BY skey, ts) AS bin_bad
            FROM raw
        ),
        -- One row per (subject, timestep). `ts` IS the timestep, so there is
        -- no separate first_at to carry: an earlier version selected
        -- min(finished_at) here, which does not exist past `raw` and meant
        -- this query had never once been executed.
        runs AS (
            SELECT skey, ts, bin_bad AS bad,
                   string_agg(sub_names, ',')
                     FILTER (WHERE bad = bin_bad)                 AS sub_names,
                   lead(ts) OVER (PARTITION BY skey ORDER BY ts)   AS next_at
            FROM marked
            GROUP BY skey, ts, bin_bad
        ),
        grp AS (
            SELECT *,
                   row_number() OVER (PARTITION BY skey ORDER BY ts)
                 - row_number() OVER (PARTITION BY skey, bad ORDER BY ts)
                   AS g
            FROM runs
        )
        SELECT skey, g, bad,
               -- Timesteps, not raw runs. For a combined subject two tiers
               -- reporting in one minute is ONE observation of that minute,
               -- so counting both would double its weight in availability.
               count(*)                                       AS n_runs,
               min(ts)                                        AS started,
               -- The episode ends when the next timestep happens, not at the
               -- last bad one: measuring to the last bad reading understates
               -- every outage by one interval.
               max(coalesce(next_at, $2))                     AS ended,
               count(*) FILTER (WHERE bad = 0)                AS n_pass,
               string_agg(sub_names, ',')                     AS sub_names
        FROM grp
        GROUP BY skey, g, bad
        ORDER BY skey, min(ts)
        """,
        since, until, like_any, list(REPORTED_STATUSES),
        sorted(_NOT_SUBJECTS), prefix_re, int(bin_s),
    )
    # Counted, not reported. See EXCLUDED_STATUSES for why these are kept out
    # of the figures and why the count still has to be shown somewhere.
    excl = await pool.fetch(
        """
        SELECT regexp_replace(check_id, $6, '') AS skey, count(*) AS n
        FROM check_runs
        WHERE check_id LIKE ANY($3::text[])
          AND NOT (check_id = ANY($5::text[]))
          AND finished_at > $1 AND finished_at <= $2
          AND status = ANY($4::text[])
        GROUP BY 1
        """,
        since, until, like_any, list(EXCLUDED_STATUSES),
        sorted(_NOT_SUBJECTS), prefix_re,
    )

    # Was each subject already unhealthy when the window opened? An episode
    # that begins before `since` is measured from the window edge and would
    # otherwise be reported at that clipped length as though it were the whole
    # thing. The lookback is bounded at 14 days so a long-dead product costs a
    # bounded index scan; beyond that we say "already running" without a date.
    boundary = await pool.fetch(
        """
        WITH per_check AS (
            -- Lower-bounded on purpose. Without `finished_at > $1 - 1 day`
            -- this DISTINCT ON walks every run a check has ever recorded to
            -- find the newest one before the window, which cost 2.8s of a
            -- 3.1s report. The newest run before `since` is at most one
            -- cadence interval back; a check silent for a whole day has no
            -- boundary state worth reporting.
            SELECT DISTINCT ON (check_id) check_id, status,
                   regexp_replace(check_id, $5, '') AS skey
              FROM check_runs
             WHERE check_id LIKE ANY($2::text[])
               AND NOT (check_id = ANY($4::text[]))
               AND finished_at <= $1 AND finished_at > $1 - interval '1 day'
               AND status = ANY($3::text[])
             ORDER BY check_id, finished_at DESC
        ),
        -- Collapse the families to one state per subject, worst wins, so a
        -- combined subject is "unhealthy at the window edge" when EITHER tier
        -- was. A subject whose worst edge reading was a pass is dropped, same
        -- as before.
        per_subject AS (
            SELECT skey,
                   max(CASE WHEN status IN ('fail','error') THEN 2
                            WHEN status = 'warn' THEN 1 ELSE 0 END) AS cls
              FROM per_check
             GROUP BY skey
        )
        SELECT s.skey, s.cls,
               -- MAX across the families, which is an UPPER BOUND on when the
               -- combined reading was last healthy: the worst-of cannot have
               -- been healthy after the later tier stopped passing. An upper
               -- bound here makes the "already running since X" duration a
               -- lower bound, so the report never claims a longer outage than
               -- the data supports.
               (SELECT max(c.finished_at) FROM check_runs c
                 WHERE c.check_id LIKE ANY($2::text[])
                   AND regexp_replace(c.check_id, $5, '') = s.skey
                   AND c.finished_at <= $1
                   AND c.finished_at > $1 - interval '14 days'
                   AND c.status = 'pass') AS last_pass
          FROM per_subject s
         WHERE s.cls > 0
        """,
        since, like_any, list(REPORTED_STATUSES),
        sorted(_NOT_SUBJECTS), prefix_re,
    )
    prior: dict[str, dict] = {
        r["skey"]: {"cls": int(r["cls"]), "last_pass": r["last_pass"]}
        for r in boundary
    }

    subs: dict[str, Subject] = {}
    for r in rows:
        key = r["skey"]
        sub = subs.setdefault(key, Subject(key=key, label=key))
        n = int(r["n_runs"])
        # Every run reaching here is a pass, a warn or a fail — the SQL filters
        # the rest out — so the denominator is simply the runs that produced a
        # verdict about the monitored thing.
        sub.judged += n
        sub.passed += int(r["n_pass"] or 0)
        cls = int(r["bad"])
        if cls:
            seconds = (r["ended"] - r["started"]).total_seconds()
            names = {x for x in (r["sub_names"] or "").split(",") if x}
            (sub.warn_subs if cls == 1 else sub.fail_subs).update(names)
            ep = {"started": r["started"], "ended": r["ended"],
                  "seconds": seconds, "runs": n}
            if cls == 2 and n >= 2:
                sub.outages.append(ep)
            elif cls == 2:
                sub.blips += 1
                sub.blip_seconds += seconds
            elif n >= 2:
                sub.degraded.append(ep)
            else:
                sub.degraded_blips += 1
            # Rows arrive ordered by start, so the first bad group of a
            # subject is the only one that can abut the window edge.
            if sub._boundary is None:
                sub._boundary = {"cls": cls, "n": n, "ep": ep,
                                 "seconds": seconds}

    for key, sub in subs.items():
        p = prior.get(key)
        b = sub._boundary
        if not p or not b or b["cls"] != p["cls"]:
            continue
        ep = b["ep"]
        ep["truncated"] = True
        ep["true_started"] = p["last_pass"]
        if b["n"] < 2:
            # A 14-hour outage whose last run lands one check inside the
            # window is not a blip. Promote it out of the blip counters so
            # the sentence calls it what it was.
            if b["cls"] == 2:
                sub.blips -= 1
                sub.blip_seconds -= b["seconds"]
                sub.outages.append(ep)
            else:
                sub.degraded_blips -= 1
                sub.degraded.append(ep)

    for r in excl:
        key = r["skey"]
        subs.setdefault(key, Subject(key=key, label=key)).excluded += int(r["n"])
    return subs


async def _verdicts(pool, since, until,
                    prefixes: tuple[str, ...]) -> dict[str, dict[str, int]]:
    """Named radarca verdicts (GHOST_UP and friends) per subject.

    Only the radarca checks emit a `→ VERDICT` in their summary; the backend
    checks state an age and a limit and carry no verdict vocabulary at all. So
    a backend-only subject simply has no verdicts, and a combined subject's
    verdicts come from its frontend half. That is the honest answer rather than
    a gap: "reported online but sent nothing" is a statement about what the
    display tier CLAIMED, which only the display tier can be wrong about.
    """
    rows = await pool.fetch(
        """
        SELECT regexp_replace(check_id, $4, '') AS skey,
               substring(summary from '→ ([A-Z_]+)') AS verdict,
               count(*) AS n
        FROM check_runs
        WHERE check_id LIKE ANY($3::text[])
          AND NOT (check_id = ANY($5::text[]))
          AND finished_at > $1 AND finished_at <= $2
          AND status IN ('fail','error','warn')
        GROUP BY 1, 2
        """,
        since, until, [p + "%" for p in prefixes], _prefix_re(prefixes),
        sorted(_NOT_SUBJECTS),
    )
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        if not r["verdict"]:
            continue
        d = out.setdefault(r["skey"], {})
        d[r["verdict"]] = d.get(r["verdict"], 0) + int(r["n"])
    return out


async def _buckets(pool, since, until, prefixes: tuple[str, ...],
                   bin_s: int = 0,
                   n_buckets: int = 8) -> dict[str, list[float | None]]:
    """Availability per equal slice of the window — the shape of the day.

    Cheap to compute and it answers "when" without a sentence: a single
    contiguous outage looks different from the same downtime scattered.

    Two levels of grouping, for the same reason _subject_rows has them: the
    inner one collapses a subject's tiers to one reading per timestep (worst
    wins), the outer one aggregates those timesteps into the report's slices.
    With `bin_s = 0` the inner grouping is per-run and collapses nothing.
    """
    span = (until - since).total_seconds() / n_buckets
    rows = await pool.fetch(
        """
        WITH raw AS (
            SELECT regexp_replace(check_id, $6, '') AS skey,
                   CASE WHEN $8 > 0
                        THEN to_timestamp(
                               floor(extract(epoch from finished_at) / $8) * $8)
                        ELSE finished_at END AS ts,
                   floor(extract(epoch from (finished_at - $1)) / $4)::int AS b,
                   status
            FROM check_runs
            WHERE check_id LIKE ANY($3::text[])
              AND NOT (check_id = ANY($7::text[]))
              AND finished_at > $1 AND finished_at <= $2
        ),
        -- One reading per (subject, timestep). `bool_or` on the excluded
        -- statuses rather than a count, because a timestep where one tier
        -- errored and the other reported cleanly IS a conclusive timestep --
        -- the error is a fact about one probe, not about the subject. It is
        -- only excluded when NOTHING in the timestep produced a verdict.
        step AS (
            SELECT skey, ts, min(b) AS b,
                   -- ONLY the reported statuses set the reading. An `error`
                   -- maps to NULL, which max() ignores, so a timestep whose
                   -- other tier passed reads as a pass. Mapping it to 2 (as
                   -- the single-family version could afford to, because its
                   -- counters filtered error rows out one level down) made
                   -- every half-blind minute read as a FAILED minute: XSCW
                   -- with a dead frontend probe and a perfectly healthy
                   -- backend came out at 0% availability instead of 100%.
                   max(CASE WHEN status = ANY($5::text[])
                            THEN CASE WHEN status = 'fail' THEN 2
                                      WHEN status = 'warn' THEN 1
                                      ELSE 0 END
                       END)                                         AS bad,
                   bool_or(status = ANY($5::text[]))                AS any_reported
            FROM raw
            GROUP BY skey, ts
        )
        SELECT skey, b,
               count(*) FILTER (WHERE any_reported)                 AS n,
               count(*) FILTER (WHERE any_reported AND bad = 0)     AS n_pass,
               count(*) FILTER (WHERE any_reported AND bad = 2)     AS n_fail,
               count(*) FILTER (WHERE any_reported AND bad = 1)     AS n_warn,
               count(*) FILTER (WHERE NOT any_reported)             AS n_excluded
        FROM step
        GROUP BY 1, 2
        """,
        since, until, [p + "%" for p in prefixes], span,
        list(REPORTED_STATUSES), _prefix_re(prefixes),
        sorted(_NOT_SUBJECTS), int(bin_s),
    )
    out: dict[str, list[dict | None]] = {}
    for r in rows:
        key = r["skey"]
        arr = out.setdefault(key, [None] * n_buckets)
        idx = min(max(int(r["b"]), 0), n_buckets - 1)
        n = int(r["n"] or 0)
        prev = arr[idx]
        cur = {
            # None, not 0%, when nothing in the slice produced a verdict. A
            # bucket that was entirely errors is "we could not see", and
            # calling that 0% healthy would invent an outage.
            "avail": (100.0 * int(r["n_pass"] or 0) / n) if n else None,
            "n":          n,
            "n_pass":     int(r["n_pass"] or 0),
            "n_fail":     int(r["n_fail"] or 0),
            "n_warn":     int(r["n_warn"] or 0),
            "n_excluded": int(r["n_excluded"] or 0),
        }
        # A timestep can straddle a slice boundary when bin_s does not divide
        # the slice, so one (skey, b) may arrive twice. Merge rather than
        # overwrite: the previous version assigned, which silently dropped
        # whichever half came first.
        if prev is None:
            arr[idx] = cur
        else:
            tot = prev["n"] + cur["n"]
            arr[idx] = {
                "avail": (100.0 * (prev["n_pass"] + cur["n_pass"]) / tot) if tot else None,
                "n": tot,
                "n_pass": prev["n_pass"] + cur["n_pass"],
                "n_fail": prev["n_fail"] + cur["n_fail"],
                "n_warn": prev["n_warn"] + cur["n_warn"],
                "n_excluded": prev["n_excluded"] + cur["n_excluded"],
            }
    return out


async def _chronic_since(pool, check_id: str, target: str):
    """When the current unbroken non-pass run began — for the 'day N' counter.

    Reuses the hold-down's definition so the report and the alarm engine agree
    on when a problem started; an inconclusive skip does not break the streak.
    """
    from .alarms.suppression import INCONCLUSIVE_SKIP_REASONS
    return await pool.fetchval(
        """
        SELECT min(finished_at) FROM check_runs
        WHERE check_id = $1 AND target = $2
          AND finished_at > coalesce(
                (SELECT max(finished_at) FROM check_runs
                  WHERE check_id = $1 AND target = $2
                    AND (status = 'pass'
                         OR (status = 'skip'
                             AND coalesce(payload->>'reason','') <> ALL($3::text[])))),
                '-infinity'::timestamptz)
        """,
        check_id, target, list(INCONCLUSIVE_SKIP_REASONS),
    )


async def _subject_keys(pool, since, until, kind: str) -> set[str]:
    """Every subject of this kind that produced any run in the window.

    Read across BOTH tiers, not just the configured one. A subject that exists
    only on the backend side must still be discovered: the xqpi profile
    registers LB1/LB2 with no radarca checks at all, so a frontend-only
    universe would report nothing on that deployment.

    Window-scoped on purpose. A radar decommissioned last month should not
    appear in today's report with an empty row; the admin picker lists the
    registry instead, which is a different question.
    """
    prefixes = _FAMILIES[kind]["combined"]
    rows = await pool.fetch(
        """
        SELECT DISTINCT regexp_replace(check_id, $4, '') AS skey
        FROM check_runs
        WHERE check_id LIKE ANY($3::text[])
          AND NOT (check_id = ANY($5::text[]))
          AND finished_at > $1 AND finished_at <= $2
        """,
        since, until, [p + "%" for p in prefixes], _prefix_re(prefixes),
        sorted(_NOT_SUBJECTS),
    )
    return {r["skey"] for r in rows}


#: What a product's percentage means. Readers took 100% for "no file missing".
AVAILABILITY_NOTE = (
    "A product's percentage is the share of its checks that passed, which depends mostly on "
    "how recent its newest picture was. It isn't a count of files, so a few missing ones may "
    "not lower it."
)


async def _composites(pool: asyncpg.Pool, until: datetime) -> dict[str, Any] | None:
    """Return the composite file counts, or None where they're off or can't be built."""
    root = SETTINGS.backend_root
    if root is None or not COMPOSITE_COUNT_ENABLED:
        return None
    try:
        # Imported here, so that a fault in the feature costs its section and not the app.
        from .composite_files import task  # noqa: PLC0415  # see above

        sets, rule = task.configured_sets(root), task.configured_rule()
        return await task.report_counts(pool, until, sets, rule)
    except Exception:
        log.exception("digest: no composite file counts in this report")
        return None


async def compute(pool, *, since: datetime, until: datetime,
                  tz: str = "America/Denver", products: bool = True,
                  cfg: dict | None = None) -> dict:
    """Everything the report states, computed once.

    Returned as plain data so the email, the JSON endpoint and any future web
    view render the same numbers rather than each recomputing them slightly
    differently.

    `cfg` is the digest settings blob. It decides, per subject, which signal
    the row is built from and whether the row appears at all — see
    subject_source / subject_shown. Passing None reports every subject from
    its kind's default, which is what the pre-v0.8 behaviour was.
    """
    zone = ZoneInfo(tz)
    cfg = cfg or {}

    async def family(kind: str, source: str, only: set[str] | None) -> list[dict]:
        """One (kind, source) group. `only` restricts to those subject keys."""
        prefixes = _FAMILIES[kind][source]
        # Binning is only meaningful when two tiers have to be reconciled; a
        # single family keeps per-run timesteps so its numbers are unchanged
        # from before this existed.
        bin_s = COMBINE_BIN_S if len(prefixes) > 1 else 0
        subs = await _subject_rows(pool, since, until, prefixes, bin_s)
        vmap = await _verdicts(pool, since, until, prefixes)
        bmap = await _buckets(pool, since, until, prefixes, bin_s)
        out = []
        for key, sub in subs.items():
            if only is not None and key not in only:
                continue
            sub.verdicts = vmap.get(key, {})
            sub.buckets = bmap.get(key, [])
            chronic = None
            avail = sub.availability
            if avail is not None and avail <= 0.5:
                # Asked of the FIRST family only. A chronic-since date is a
                # "how long has this been broken" hint for a subject already
                # at ~0% availability; resolving it across both tiers would
                # need the same worst-of merge over a 14-day lookback for a
                # single sentence.
                chronic = await _chronic_since(pool, f"{prefixes[0]}{key}", key)
            out.append({
                "key":            key,
                "kind":           kind,
                # Which signal this row was built from, so the report can say
                # so. A reader comparing two rows needs to know when one is
                # radarca's opinion and the other is the filesystem's.
                "source":         source,
                "name":           subject_name(kind, key),
                "availability":   sub.availability,
                "judged":         sub.judged,
                "excluded":       sub.excluded,
                "offline_seconds": sub.offline_seconds,
                "outages":        len(sub.outages),
                "blips":          sub.blips,
                "silent_failures": sub.silent_failures,
                "buckets":        sub.buckets,
                "chronic_since":  chronic.isoformat() if chronic else None,
                "degraded_seconds": sub.degraded_seconds,
                # Named conditions and the window-edge flag, so /api/report
                # consumers and the drilldown can say the same thing the
                # sentence says without re-deriving it from prose.
                "fail_subs":      sorted(sub.fail_subs),
                "warn_subs":      sorted(sub.warn_subs),
                "truncated":      bool(_truncation_note(sub)),
                "description":    describe(sub, kind=kind, chronic_since=chronic,
                                           now=until),
            })
        # Worst first: attention should land without hunting.
        out.sort(key=lambda d: (d["availability"] if d["availability"] is not None else 101))
        return out

    async def kind_rows(kind: str) -> list[dict]:
        """Every shown subject of this kind, each from its configured source.

        The subject universe is read from BOTH families rather than from the
        configured source, so a radar that exists only on the backend tier
        (an xqpi profile has no radarca checks at all) is still discovered and
        still reported.
        """
        universe = await _subject_keys(pool, since, until, kind)
        by_source: dict[str, set[str]] = {}
        for key in universe:
            if not subject_shown(cfg, kind, key):
                continue
            by_source.setdefault(subject_source(cfg, kind, key), set()).add(key)
        rows: list[dict] = []
        for source, keys in sorted(by_source.items()):
            rows.extend(await family(kind, source, keys))
        # Worst first: attention should land without hunting. Re-sorted here
        # because the per-source groups are each sorted only within themselves.
        rows.sort(key=lambda d: (d["availability"] if d["availability"] is not None else 101))
        return rows

    radars = await kind_rows("radar")
    prods = await kind_rows("product") if products else []

    totals = await pool.fetchrow(
        """
        SELECT count(*) AS runs,
               count(*) FILTER (WHERE status = ANY($3::text[])) AS excluded
        FROM check_runs WHERE finished_at > $1 AND finished_at <= $2
          AND NOT EXISTS (SELECT FROM unnest($4::text[]) AS p WHERE starts_with(check_id, p))
        """,
        since,
        until,
        list(EXCLUDED_STATUSES),
        list(_UNREPORTED_PREFIXES),
    )
    runs = int(totals["runs"] or 0)
    incon = int(totals["excluded"] or 0)

    return {
        "since":    since.isoformat(),
        "until":    until.isoformat(),
        "tz":       tz,
        "window_label": (f"{until.astimezone(zone):%a %d %b %H:%M %Z}"),
        "radars":   radars,
        "products": prods,
        # For a finished UTC day, not the report's window. None where nothing is counted.
        "composites": await _composites(pool, until) if products else None,
        "runs":     runs,
        "excluded": incon,
        "conclusive_pct": (100.0 * (runs - incon) / runs) if runs else None,
    }


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
# Eight blocks, one per 3 h of the window. Shape at a glance: one contiguous
# outage looks different from the same downtime scattered across the day, and
# no sentence conveys that as fast.
_BLOCKS = "▁▂▃▄▅▆▇█"


def _avail_of(b) -> float | None:
    """Availability out of a bucket. Tolerates the bare float the buckets used
    to be, so a caller holding an older payload still renders."""
    if b is None:
        return None
    return b.get("avail") if isinstance(b, dict) else b


def spark(buckets) -> str:
    """Block glyphs whose HEIGHT is the share that passed.

    Same quantity as the green portion of a timeline cell, so the text part of
    the email and the grid agree: a full block is an hour with nothing wrong,
    an empty one is an hour where nothing passed.
    """
    out = []
    for b in buckets or []:
        a = _avail_of(b)
        if a is None:
            out.append("·")            # nothing ran — not the same as 0%
        else:
            out.append(_BLOCKS[min(7, max(0, int(a / 100 * 7 + 0.5)))])
    return "".join(out) or "·" * 8


def subject_name(kind: str, key: str) -> str:
    """The human name for a radar or product, or "" when there isn't one.

    Sourced from the two places that already hold this vocabulary rather than
    from a third copy: RADAR_META for sites, check_labels for products. The
    module docstring in check_labels is explicit that emails, push payloads and
    both UIs must share one vocabulary, and a report that invented its own
    would be the surface where a drift is least likely to be noticed — nobody
    diffs yesterday's email against the dashboard.

    Imported inside the function because backend.api.routes.radars builds an
    APIRouter at import time, and digest.py is imported by check code paths
    that have no business pulling in the API layer.
    """
    if kind == "radar":
        try:
            from .api.routes.radars import RADAR_META
        except Exception:                                  # pragma: no cover
            return ""
        name = (RADAR_META.get(key) or {}).get("name") or ""
        # KBBX and friends are named after themselves in RADAR_META; repeating
        # the id as its own name reads like a bug in the report.
        return "" if name == key else name
    from .check_labels import product_label
    name = product_label(key)
    return "" if name == key else name


def subject_title(kind: str, key: str) -> str:
    """`XSWR · Sawyer Ridge` — id first, because the id is what appears in
    alarms, check ids and the evidence links, and the name is what tells a
    reader which hillside that is."""
    name = subject_name(kind, key)
    return f"{key} · {name}" if name else key


def evidence_url(public_url: str, check_id: str, target: str,
                 since: str, until: str,
                 status: str = "fail,error,warn,skip") -> str | None:
    """Deep link to the runs behind a row.

    Every declaration in the report links to the filtered history view that
    produced it, so a reader can check a claim rather than trust it. /history
    already accepts exactly these filters.

    The link carries a status filter, and must. A product check runs every
    ~60 s, so the 24 h window behind one of these rows holds ~1,440 runs while
    /history renders the newest 500 — meaning the link opened on the last ~8
    hours of the window and, on 2026-09-11, showed every one of qpe_15min,
    qpe_1hr, precip_rate_radar and comp_ref as unbroken green while the report
    correctly said 99.5-99.8%. All fourteen of their non-passing runs were in
    the truncated older end. The evidence link disproved the report.

    Every row is linked, healthy ones included. For a row with something wrong
    the filtered view is the evidence for it; for a row at 100% it is the
    evidence that there was nothing — an empty list is a real answer to "show
    me the checks that did not pass", and on a clean row with excluded runs it
    is where those runs can be seen. `skip` and `error` are in the filter for
    that reason even though the report no longer counts them: the disclosure
    line says how many were left out, and this is the link that shows them.
    """
    if not public_url:
        return None
    from urllib.parse import quote

    def _short(iso: str) -> str:
        # Minute precision, no microseconds, no +00:00 to percent-encode. The
        # full ISO form produced 180-character links that made the plain-text
        # part unreadable — and the text part is what a phone shows when it
        # cannot render HTML, so it has to stay legible.
        return iso.split(".")[0].replace("+00:00", "") + "Z"

    return (f"{public_url}/history?check_id={quote(check_id, safe='')}"
            f"&target={quote(target, safe='')}"
            f"&since={_short(since)}&until={_short(until)}&tab=checks"
            f"&status={quote(status, safe=',')}")


def _rows(data: dict, kind: str) -> list[dict]:
    return data["radars"] if kind == "radar" else data["products"]


def render_text(data: dict[str, Any], public_url: str = "",
                title: str = "") -> str:
    """Render the plain-text part, shown by clients that cannot do HTML.

    Args:
        data: The computed report.
        public_url: The dashboard to link to, or empty to omit links.
        title: What the report calls itself, or empty for the default.

    Returns:
        The text body.
    """
    since, until = data["since"], data["until"]
    L: list[str] = []
    L.append(f"{title.strip() or default_title()} — 24 h to "
             f"{data['window_label']}")
    L.append("")

    for kind, heading in (("radar", "RADARS"), ("product", "PRODUCTS")):
        rows = _rows(data, kind)
        if not rows:
            continue
        # Every subject gets its own row, including the perfectly healthy ones.
        # They used to collapse into a single "N nominal: A, B, C" line to keep
        # the report short, but that hid the number a reader most often wants
        # to confirm — a radar at 100% reads differently from a radar merely
        # absent from the trouble list, and the rows are already sorted worst
        # first, so a clean subject costs two lines at the bottom rather than
        # attention at the top.
        listed = rows
        # Two lines per subject rather than one wide row. Adding the name to
        # the aligned column pushed it past 100 characters — `fcst_total_precip_cum
        # · Forecast — Cumulative Precipitation` is 57 on its own — and the
        # text part is what a phone shows when it cannot render the HTML, so it
        # has to stay inside a narrow screen.
        L.append(heading)
        for r in listed:
            av = "n/a" if r["availability"] is None else f"{r['availability']:.1f}%"
            # `kind` from the section being rendered, not from the row: the
            # section always knows it, and requiring every caller to carry it
            # on each row made render_text throw on a payload that was
            # otherwise complete.
            L.append(f"  {subject_title(kind, r['key'])}")
            L.append(f"    {spark(r['buckets'])}  {av:>6}  {r['description']}")
            url = evidence_url(public_url, evidence_check_id(kind, r), r["key"], since, until)
            if url:
                L.append(f"    {url}")
        L.append("")

    composites = data.get("composites")
    if composites:
        L.append(f"COMPOSITE FILES, {composites['day']} UTC")
        for r in composites["rows"]:
            L.append(f"  {r['label']}")
            L.append(f"    {r['description']}")
        L.append("")

    if data["products"]:
        L.append(AVAILABILITY_NOTE)
    if data["runs"]:
        L.append(f"{data['runs']:,} checks · {data['conclusive_pct']:.1f}% conclusive")
        if data.get("excluded"):
            L.append(f"{data['excluded']:,} runs are not counted above — the check "
                     f"errored, or declined to judge because something it "
                     f"depends on was already down. Every percentage in this report "
                     f"comes only from checks that returned pass, warn or fail.")
    return "\n".join(L)


#: How long a title may be, in characters.
#:
#: Gmail shows roughly the first 70 characters of a subject on a phone,
#: and the verdict comes after the title, so a long one would push the
#: part that matters off the end of the line it is there to lead.
TITLE_LIMIT = 48


def default_title() -> str:
    """What this deployment calls its report when nothing is configured.

    Returns:
        The profile's name and the product, e.g. "AQPI Sentinel".
    """
    from .config import SETTINGS as _S
    name = (_S.profile or "").strip().upper()
    return f"{name} Sentinel" if name else "Sentinel"


def report_title(cfg: dict[str, Any] | None = None) -> str:
    """The name the report goes out under.

    Args:
        cfg: The digest config, or None for the deployment's own name.

    Returns:
        The configured title, or the deployment's name when none is set.
    """
    want = str((cfg or {}).get("title") or "").strip()
    return want or default_title()


def subject_line(data: dict[str, Any], title: str = "") -> str:
    """Verdict first, so the report is readable without opening it.

    Args:
        data: The computed report.
        title: What the report calls itself, or empty for the default.

    Returns:
        The subject line.
    """
    who = title.strip() or default_title()
    rows = data["radars"] + data["products"]
    down = [r for r in rows if r["availability"] is not None and r["availability"] <= 0.5]
    degraded = [r for r in rows
                if r["availability"] is not None and 0.5 < r["availability"] < 95]
    if down and degraded:
        return f"{who} — {len(down)} down, {len(degraded)} degraded"
    if down:
        return f"{who} — {len(down)} down"
    if degraded:
        return f"{who} — {len(degraded)} degraded"
    return f"{who} — all nominal"


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------
# Email HTML is not web HTML. Rules that shape everything below:
#   * Tables for layout — Outlook still uses Word's rendering engine, and
#     flexbox/grid do not exist there.
#   * Inline styles — several clients strip <style> blocks entirely, so the
#     <style> block carries only the dark-mode and small-screen niceties and
#     nothing the layout depends on.
#   * One column, always. A two-column layout that "collapses" on mobile needs
#     media queries that Outlook and some webmail ignore; a single column is
#     legible everywhere without them.
#   * No external images. Most clients block them by default, so a bar chart
#     made of images would simply be missing — the bars are table cells with
#     background colors instead, which always render. Unicode blocks (▇█)
#     were the other option and they render inconsistently across fonts.
#   * Color never carries meaning alone — every row states its percentage and
#     its description in words.

# The timeline's LIGHT-theme palette, verbatim from frontend/src/app.css. Email
# renders on a light ground, so the light theme is the right one to mirror, and
# mirroring it is the point: a reader who opens the grid after reading the
# report must not have to translate. Two of these had already drifted — the
# report was using #d97706 / #dc2626 where the grid uses #9a6905 / #B91C1C —
# and `error` had no colour here at all, so the one status with its own hue on
# the grid was being folded into a percentage.
_C_OK    = "#16a34a"    # --color-ok      green-600
_C_WARN  = "#9a6905"    # --color-warn    deep gold
_C_BAD   = "#B91C1C"    # --color-fail    red-700
# Kept, unused by the swatches on purpose. `error` and `skip` no longer set a
# colour here — the report covers pass/warn/fail only — but the grid still draws
# them, and leaving the two palettes side by side is what stops someone
# "restoring" a different violet later. See REPORTED_STATUSES.
_C_ERROR = "#6D28D9"    # --color-error   violet-700  (timeline only)
_C_SKIP  = "#6f7568"    # --color-faint   violet's grey sibling (timeline only)
_C_NONE  = "#d1d5db"    # nothing ran at all


def avail_color(pct: float | None) -> str:
    if pct is None:
        return _C_NONE
    if pct >= 99.5:
        return _C_OK
    if pct >= 95.0:
        return "#65a30d"
    if pct >= 50.0:
        return _C_WARN
    return _C_BAD


# Bottom-up severity order, identical to the timeline's DEFECT_ORDER.
_BAR_PX = 16          # swatch height, matching the template's height="16"
_BAR_MIN_PX = 3       # the report's MIN_BAD_PX — a rare defect must stay visible


def bar_bands(bucket) -> list[dict]:
    """One swatch's stacked bands, TOP-first for HTML table rows.

    The same encoding as a timeline cell: fail, error, warn, skip and then the
    share that really passed, each sized by its share of the bucket. The grid
    draws bottom-up with a CSS gradient; email cannot use gradients reliably
    (Outlook renders through Word), so the swatch is a nested table of
    background-coloured rows and the order is reversed to suit.

    Defect bands carry a floor so one failure in a busy bucket still shows.
    `pass` deliberately has none — rounding a 1% healthy share up to a visible
    slice would make an almost-entirely-broken swatch read as less broken,
    which is the one direction this must never fail in. Same asymmetry, and the
    same reason, as timelineFill.ts.
    """
    if not bucket or not (bucket.get("n") if isinstance(bucket, dict) else 0):
        # No run in this slice produced a verdict — either nothing ran, or
        # everything that ran errored or was skipped. Neutral grey, never
        # green: "we have nothing to show you" must not look like "all clear".
        return [{"color": _C_NONE, "px": _BAR_PX}]
    n = bucket["n"]
    parts: list[tuple[str, float, int]] = []      # (color, share, min_px)
    for key, color in (("n_fail", _C_BAD), ("n_warn", _C_WARN)):
        c = int(bucket.get(key) or 0)
        if c > 0:
            parts.append((color, min(1.0, c / n), _BAR_MIN_PX))
    used_share = sum(s for _, s, _ in parts)
    if 1.0 - used_share > 0:
        parts.append((_C_OK, 1.0 - used_share, 0))

    if len(parts) == 1:
        return [{"color": parts[0][0], "px": _BAR_PX}]

    px = [max(m, round(s * _BAR_PX)) for _, s, m in parts]
    total = sum(px)
    while total > _BAR_PX:
        bi = -1
        for i, (_, _, m) in enumerate(parts):
            if px[i] > m and (bi == -1 or px[i] > px[bi]):
                bi = i
        if bi == -1:
            break
        px[bi] -= 1
        total -= 1
    # Reverse: HTML rows paint top-down, the encoding stacks bottom-up.
    return [{"color": c, "px": q}
            for (c, _, _), q in zip(reversed(parts), reversed(px)) if q > 0]


def blend_color(bucket) -> str:
    """One colour for a bin, mixed from what actually happened in it.

    The compact fallback used a four-step ramp on the bin's availability, which
    could not tell a bin that was 40% WARN from one that was 40% FAIL — both
    landed on the same gold. Mixing the status colours in proportion says which
    it was: a mostly-passing bin with a little fail leans green-with-red in it,
    a mostly-failing one leans red.

    Straight weighted average in sRGB. Perceptually it is not the most
    sophisticated blend available, but it is monotone — more fail always moves
    the swatch toward red — and monotone is the property a reader relies on.

    Note what this deliberately does NOT do: it does not floor the failing
    share the way the stacked bars do. A bin that is 1% fail blends to very
    nearly green. That is the honest consequence of asking one colour to carry
    a proportion, and it is why the stacked form is the default and this is the
    fallback — not the other way round.
    """
    if not bucket or not (bucket.get("n") if isinstance(bucket, dict) else 0):
        return _C_NONE
    n = bucket["n"]
    parts = ((_C_BAD, int(bucket.get("n_fail") or 0)),
             (_C_WARN, int(bucket.get("n_warn") or 0)),
             (_C_OK, int(bucket.get("n_pass") or 0)))
    tot = sum(c for _, c in parts)
    if not tot:
        return _C_NONE
    r = g = b = 0.0
    for hexc, count in parts:
        w = count / tot
        r += int(hexc[1:3], 16) * w
        g += int(hexc[3:5], 16) * w
        b += int(hexc[5:7], 16) * w
    return f"#{round(r):02x}{round(g):02x}{round(b):02x}"


def bar_cells(buckets) -> list[dict]:
    """Eight swatches, each carrying its bands and a tooltip."""
    out = []
    for b in (buckets or [None] * 8):
        a = _avail_of(b)
        if b is None:
            title = "no checks"
        else:
            bits = [f"{a:.0f}% healthy"] if a is not None else ["nothing conclusive"]
            for label, key in (("fail", "n_fail"), ("warn", "n_warn")):
                c = int(b.get(key) or 0) if isinstance(b, dict) else 0
                if c:
                    bits.append(f"{c} {label}")
            # Named in the tooltip even though it sets no colour, so a grey
            # swatch can be told apart from one where nothing ran at all.
            ex = int(b.get("n_excluded") or 0) if isinstance(b, dict) else 0
            if ex:
                bits.append(f"{ex} not counted")
            title = " · ".join(bits)
        bands = bar_bands(b)
        out.append({
            # Used only by the compact fallback: one colour for the whole bin,
            # mixed from its composition rather than stepped off its
            # availability, so 40% warn and 40% fail no longer look identical.
            "color": blend_color(b),
            "bands": bands,
            # Only where it says something the swatch does not: a plain
            # single-status bin is already its own answer, and 152 tooltips
            # cost ~6 KB against a budget that decides whether the bars stay
            # proportional at all.
            #
            # The exceptions are the bins whose colour is ambiguous. A bin with
            # excluded runs, and a grey bin with no verdict at all, both need
            # words — grey otherwise cannot be told apart from a slice where
            # nothing ran, which is a different statement. Dropping those was
            # the first version of this trim and it undid a property added two
            # releases ago.
            "title": title if (len(bands) > 1
                               or (isinstance(b, dict)
                                   and (b.get("n_excluded") or not b.get("n")))
                               or b is None) else "",
        })
    return out


# === Load-bearing: the limit applies to the ENCODED body, not the HTML ===
#
# Gmail clips a body over ~102 KB and drops the tail silently, which on this
# report means losing its own conclusion. The trap is the unit: the HTML goes
# on the wire quoted-printable — that is what EmailMessage.add_alternative
# picks for this content — and QP costs +11% on our markup, because `·` and
# `—` are multi-byte and every `=` and high byte expands.
#
# So the old 95,000-on-len(html) threshold was unsafe in the direction that
# matters. 95,000 HTML bytes is ~105,450 on the wire, past the clip: there was
# a live window, roughly 92,000-95,000 HTML bytes, where the guard said "fine"
# and Gmail truncated the report anyway.
#
# Measure what ships. _wire_len encodes exactly as the send path does rather
# than applying a fudge factor, because the inflation depends on how much
# non-ASCII a given report happens to contain.
_GMAIL_CLIP_BYTES = 102_400
_COMPACT_ABOVE_WIRE_BYTES = 98_000       # ~4 KB of margin on the real number


def _wire_len(html: str) -> int:
    """Bytes this HTML becomes once MIME-encoded for sending."""
    import quopri
    return len(quopri.encodestring(html.encode("utf-8")))


def render_html(data: dict[str, Any], public_url: str = "", *,
                compact: bool | None = None, title: str = "") -> str:
    """Render the report.

    `compact` draws each bin as one solid swatch instead of a proportional
    stack. It is chosen automatically: the stacked form is what Outlook can
    actually show — Word has no CSS gradients, so the gradient version that
    preceded it collapsed to the bin's WORST status and painted a 95%-healthy
    bin solid red — but stacked bins cost about four times the markup, and on a
    day where every bin is mixed the report passes Gmail's ~102 KB clip.

    Losing proportional detail is a real cost. Losing the tail of the report,
    silently, is a worse one, so detail is what gives way. Passing True or
    False overrides the automatic choice for tests and previews.

    Args:
        data: The computed report.
        public_url: The dashboard to link to, or empty to omit links.
        compact: Override the automatic choice made above.
        title: What the report calls itself, or empty for the default.

    Returns:
        The HTML body.
    """
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    from pathlib import Path as _P
    env = Environment(
        loader=FileSystemLoader(str(_P(__file__).parent / "templates")),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True, lstrip_blocks=True,
    )
    env.globals.update(bar_cells=bar_cells, avail_color=avail_color,
                       evidence_url=evidence_url, evidence_check_id=evidence_check_id)
    sections = []
    for kind, heading in (("radar", "Radars"), ("product", "Products")):
        rows = _rows(data, kind)
        if not rows:
            continue
        # Every subject, healthy ones included — see the note in render_text.
        sections.append({
            "heading": heading,
            "kind":    kind,
            "rows":    rows,
        })
    def _render(*, is_compact: bool) -> str:
        # Annotated because jinja2 ships no stubs here, so `render` is Any and
        # the declared `-> str` would otherwise go unchecked.
        out: str = env.get_template("digest.html").render(
            d=data, sections=sections, public_url=public_url,
            compact=is_compact,
            title=title.strip() or default_title(),
            subject=subject_line(data, title),
            availability_note=AVAILABILITY_NOTE if data["products"] else "",
        # Web-safe stack on purpose. Email clients are inconsistent about
        # system-font keywords, and the long -apple-system stack cost ~3 KB
        # repeated across every row for a difference nobody would notice.
            F="Helvetica,Arial,sans-serif",
        )
        return out

    html = _render(is_compact=bool(compact))
    # === Load-bearing: Gmail CLIPS a message body over ~102 KB ===
    #
    # It truncates mid-document and appends a "View entire message" link, so
    # the tail of the report — the confidence line and the dashboard button —
    # silently disappears for the readers most likely to be on Gmail. Template
    # indentation alone accounted for a third of the payload. Collapsing
    # whitespace between tags is safe here: there is no <pre> and no element
    # whose rendering depends on inter-tag spacing.
    import re as _re

    def _squeeze(s: str) -> str:
        s = _re.sub(r">\s+<", "><", s)
        return _re.sub(r"\s{2,}", " ", s)

    html = _squeeze(html)
    if compact is None:
        # After squeezing, because that is what ships.
        wire = _wire_len(html)
        if wire > _COMPACT_ABOVE_WIRE_BYTES:
            log.warning("digest: %d bytes on the wire with stacked bins (%d of "
                        "HTML), past the %d limit — re-rendering compact",
                        wire, len(html), _COMPACT_ABOVE_WIRE_BYTES)
            html = _squeeze(_render(is_compact=True))
    return html


# ---------------------------------------------------------------------------
# Daily send
# ---------------------------------------------------------------------------
class DigestTask:
    """Sends the report once a day at a wall-clock local hour.

    A wall-clock hour rather than a 24 h interval, for the same reason the
    retention sweep uses one: an interval timer restarts on every deploy, so a
    frequently-deployed service would send the report at a drifting time, or
    twice, or not at all on a day with two restarts.

    The guard is the (date, hour) it last sent in the CONFIGURED zone, not
    UTC. Getting that wrong would put the report an hour out twice a year at
    the DST boundaries — the same class of bug as radar-display's Mountain
    timestamps, and just as invisible until someone notices the mail arrives
    at the wrong time.

    That guard is PERSISTED, not held in memory. A restart inside the send
    hour would otherwise re-send: the tick runs every five minutes, so a
    deploy at 07:20 finds hour == 7 and no record of having sent, and every
    recipient gets the report twice. Held in memory the claim was worth
    exactly as much as the process's uptime, which is the one thing a deploy
    takes away.

    The claim is made BEFORE sending and conditionally, in one statement, so
    the failure mode is a skipped report rather than a duplicate one — the
    right way round for mail that goes to a mailing list — and so two backends
    against one database cannot both win the day.
    """

    STATE_KEY = "digest_state"

    def __init__(self, app, cfg: dict | None = None):
        self.app = app
        self.cfg = dict(DEFAULTS)
        if cfg:
            self.cfg.update(cfg)
        self._task = None
        # Set when the schedule changes under us; the next tick releases the
        # persisted claim so moving the hour forward still sends today.
        self._release_claim = False
        self.last_result: dict | None = None

    def reload(self, cfg: dict) -> None:
        """Apply a config change from the admin UI without a restart."""
        was = (self.cfg.get("enabled"), self.cfg.get("hour"), self.cfg.get("tz"))
        self.cfg = dict(DEFAULTS)
        self.cfg.update(cfg or {})
        if was != (self.cfg.get("enabled"), self.cfg.get("hour"), self.cfg.get("tz")):
            # Don't carry a "already sent today" claim across a schedule
            # change, or moving the hour forward silently skips today's
            # report. Deferred to the next tick because reload() is called
            # from a request handler and must not block on the database.
            self._release_claim = True
        log.info("digest: config reloaded — enabled=%s %02d:00 %s -> %d recipient(s)",
                 self.cfg.get("enabled"), int(self.cfg.get("hour", 7)),
                 self.cfg.get("tz"), len(self.cfg.get("recipients") or []))

    async def start(self) -> None:
        import asyncio
        self._task = asyncio.create_task(self._loop(), name="digest")
        log.info("digest: armed — enabled=%s, %02d:00 %s, %d recipient(s)",
                 self.cfg.get("enabled"), int(self.cfg.get("hour", 7)),
                 self.cfg.get("tz"), len(self.cfg.get("recipients") or []))

    async def stop(self) -> None:
        import asyncio
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    async def _loop(self) -> None:
        import asyncio
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("digest: tick failed")
            await asyncio.sleep(300)

    async def _tick(self) -> None:
        if not self.cfg.get("enabled"):
            return
        recipients = [r for r in (self.cfg.get("recipients") or []) if r]
        if not recipients:
            return
        try:
            zone = ZoneInfo(str(self.cfg.get("tz") or "UTC"))
        except Exception:
            log.error("digest: unknown timezone %r — not sending",
                      self.cfg.get("tz"))
            return
        now_local = datetime.now(timezone.utc).astimezone(zone)
        pool = self.app.state.store.pool
        if self._release_claim:
            self._release_claim = False
            await self._release(pool)
        if now_local.hour != int(self.cfg.get("hour", 7)):
            return
        if not await self._claim(pool, now_local.date().isoformat()):
            return
        await self.send(recipients)

    async def _claim(self, pool, day: str) -> bool:
        """Claim `day` as sent, returning False if it was already claimed.

        One statement, so the check and the write cannot be separated by a
        restart or by a second backend. The conditional DO UPDATE is what
        makes it a claim rather than a read-then-write: a conflicting row
        whose date already equals `day` matches no WHERE, updates nothing,
        and returns nothing.
        """
        try:
            row = await pool.fetchrow(
                """
                INSERT INTO settings (key, value, updated_at, updated_by)
                VALUES ($1, jsonb_build_object('last_sent_date', $2::text),
                        now(), 'digest')
                ON CONFLICT (key) DO UPDATE
                   SET value = jsonb_build_object('last_sent_date', $2::text),
                       updated_at = now(), updated_by = 'digest'
                 WHERE settings.value->>'last_sent_date' IS DISTINCT FROM $2::text
                RETURNING key
                """,
                self.STATE_KEY, day,
            )
        except Exception:
            # A database that cannot record the claim cannot be trusted not to
            # send twice, so don't send. Louder than a duplicate would be, and
            # the report is a day's summary — missing one is recoverable from
            # /api/report/daily, an unwanted second copy to a mailing list is
            # not.
            log.exception("digest: could not claim %s — not sending", day)
            return False
        return row is not None

    async def _release(self, pool) -> None:
        try:
            await pool.execute("DELETE FROM settings WHERE key = $1",
                               self.STATE_KEY)
        except Exception:
            log.exception("digest: could not release the send claim")

    async def send(self, recipients: list[str]) -> dict:
        from .auth.email import send_transactional
        from .config import SETTINGS as _S
        pool = self.app.state.store.pool
        until = datetime.now(timezone.utc)
        since = until - timedelta(hours=24)
        data = await compute(pool, since=since, until=until,
                             tz=str(self.cfg.get("tz") or "UTC"),
                             products=bool(self.cfg.get("products", True)),
                             cfg=self.cfg)
        title = report_title(self.cfg)
        subject = subject_line(data, title)
        text = render_text(data, _S.public_url, title)
        html = render_html(data, _S.public_url, title=title)
        sent, failed = [], []
        for to in recipients:
            ok, err = await send_transactional(pool, to=to, subject=subject,
                                               body=text, html=html)
            (sent if ok else failed).append(to if ok else f"{to}: {err}")
            if not ok:
                log.error("digest: delivery to %s failed — %s", to, err)
        self.last_result = {
            "at": until.isoformat(), "subject": subject,
            "sent": sent, "failed": failed,
        }
        log.info("digest: sent to %d/%d recipient(s)", len(sent), len(recipients))
        return self.last_result
