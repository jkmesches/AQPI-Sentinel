"""Universal Check interface and result envelope.

This is the hinge for extensibility: every monitoring probe — current or
future, HTTP or filesystem or SSH or anything else — is a ``Check`` subclass
that emits a ``CheckResult``. The scheduler, store, alarm router, API, and
frontend all consume the generic ``CheckResult`` shape.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from .transports import CheckContext


Status = Literal["pass", "warn", "fail", "skip", "error"]

# Payload key a check sets to True once it has timed a condition itself and the
# alarm should open now. The alarm engine then skips the route's hold-down for
# that result.
HOLD_MET = "hold_met"


@dataclass
class CheckResult:
    """One execution of a check. Persisted to ``check_runs``; numerics in
    ``metrics`` are also written to ``metric_samples`` for time-series."""

    check_id:    str
    target:      str
    stage:       str
    status:      Status
    started_at:  datetime
    finished_at: datetime
    summary:     str                       = ""
    payload:     dict[str, Any]            = field(default_factory=dict)
    metrics:     dict[str, float]          = field(default_factory=dict)
    artifacts:   list[str]                 = field(default_factory=list)


class Check:
    """Subclass + override the class attributes + ``run()``.

    For parameterized checks (one per product / radar / mount point) override
    ``__init__`` and set the instance-specific attributes there, then register
    each instance with ``register(MyCheck(target="X"))`` instead of decorating
    the class.
    """

    id:         str = ""
    stage:      str = ""
    target:     str = ""
    cadence_s:  int = 60
    depends_on: list[str] = []
    # Dependencies used for ALARM SUPPRESSION ONLY — they do not cause the
    # scheduler to demote this check's result to `skip`.
    #
    # `depends_on` means "if that is broken, my observation is meaningless
    # collateral" (origin unreachable -> per-radar results are unknowable), so
    # the scheduler demotes to skip. That is wrong for a dependency which is
    # an AGGREGATE OF THIS CHECK rather than a cause of it: the fleet
    # correlation check is computed from the radar verdicts, so letting it
    # demote them would have an aggregate marking its own inputs "not
    # measured" when in fact we measured them precisely. Use this instead to
    # get one page instead of five while keeping every per-radar verdict
    # visible and true.
    alarm_only_depends_on: list[str] = []
    # Which published tree this check actually read, for checks that read one.
    #
    # Not cosmetic and not derivable by the frontend. The backend-reading
    # checks do NOT all read the same share. The X-band radars and every
    # product come off the profile's main tree, while CBAND comes off the
    # SSCB tree. SENTINEL_SSCB_ROOT is therefore a separate setting and a
    # separate mount from SENTINEL_BACKEND_ROOT. Giving CBAND's backend row
    # the main tree's label is simply false, and the dashboard has no way to
    # know better unless the check that did the reading says so.
    #
    # `source_tag` is the compact form the rails show beside each trace, and
    # `source_label` is the full name for row labels and tooltips. Two fields
    # rather than one plus a truncation rule, because shortening a tree's
    # name to two characters is a judgment the source owner should make, not
    # a string operation the UI invents. See config.BACKEND_SOURCE.
    #
    # === source_tag is EXACTLY two characters ===
    #
    # Not a style preference. The tag sits between the status dot and the
    # sparkline in the home rails, so its width sets where every trace in that
    # column begins. A three-character tag on one row shifts that row's
    # sparkline right and the column stops being scannable, which is most of
    # what a column of sparklines is for. "RC", "FS" and "CB" are all two.
    # test_sparkline_metric.py asserts it.
    source_tag: str | None = None
    source_label: str | None = None
    # Whether this check's readings come from radarca, or None to judge it
    # from the stage (layer0_episode.reads_radarca). Set only where the answer
    # depends on the deployment, as L4's does on whether there is a mount.
    radarca_readings: bool | None = None
    # Emit a `timed_out` metric (0 on success, 1 on read timeout) so
    # avg(timed_out) over this check is a true truncation rate.
    #
    # Opt-in, because a rate needs BOTH outcomes. The scheduler can only see
    # failures; the success side has to come from the check itself. If a check
    # sets this without also emitting `timed_out: 0.0` on its success path the
    # metric reads 1.0 forever, and if it emits 0 without setting this it reads
    # 0.0 forever. Either way it silently lies, which is worse than absent.
    reports_timeout_rate: bool = False
    # Whether the scheduler may read DNS error words in this check's summary
    # as a failure of Sentinel's own resolver and demote the row to an
    # inconclusive skip. False for a check whose summary carries another
    # system's text, which can hold those words about its own faults. A
    # Radome component's message can, and its failing row would never page.
    dns_summary_demote: bool = True

    async def run(self, ctx: "CheckContext") -> CheckResult:
        raise NotImplementedError


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
