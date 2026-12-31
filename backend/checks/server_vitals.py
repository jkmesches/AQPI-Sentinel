"""One public check per server that pushes its vitals: whether it reports, and its disks.

These rows are readable without a login, so they carry the server's number, a general message, and
nothing else. The name, the disk, and the readings are on the pages behind the login. The payload
has only the reason's code, and there are no metrics.

They register only for the servers in SENTINEL_VITALS_SERVERS. Their alarms notify nobody for
RECORD_ONLY_TRIAL_DAYS after each server's first run (see alarms/record_only.py).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from typing_extensions import override

from ..config import VITALS_CHECK_PREFIX, VITALS_SERVERS  # noqa: TID252  the package imports relatively
from ..registry import register  # noqa: TID252  the package imports relatively
from ..vitals.health import judge  # noqa: TID252  the package imports relatively
from ..vitals.servers import Server  # noqa: TID252  the package imports relatively
from ..vitals.store import load_latest  # noqa: TID252  the package imports relatively
from .base import Check, CheckResult, utcnow

if TYPE_CHECKING:
    from .transports import CheckContext

STAGE: Final = "SRV"
CADENCE_S: Final = 60


class ServerVitalsCheck(Check):
    """Whether one server is reporting and has room on its disks."""

    stage = STAGE
    cadence_s = CADENCE_S

    def __init__(self, server: Server) -> None:
        """Watch one server.

        Args:
            server: The server, of which only the number is used.
        """
        self.id = f"{VITALS_CHECK_PREFIX}{server.number}"
        self.target = server.label
        self._number = server.number
        self._listening_since = utcnow()

    @override
    async def run(self, ctx: CheckContext) -> CheckResult:
        """Judge the server's newest row.

        Args:
            ctx: The checks' shared context, for its database pool.

        Returns:
            The verdict, in general words.

        Raises:
            RuntimeError: If there is no database pool.
        """
        started_at = utcnow()
        if ctx.pool is None:
            raise RuntimeError("no database pool")
        async with ctx.pool.acquire(timeout=10) as conn:
            latest = (await load_latest(conn, [self._number]))[self._number]
        newest = (latest.newest.t, latest.newest.data) if latest.newest else None
        verdict = judge(latest.contact, newest, utcnow(), self._listening_since)
        return CheckResult(
            check_id=self.id,
            target=self.target,
            stage=self.stage,
            status=verdict.state,
            started_at=started_at,
            finished_at=utcnow(),
            summary=verdict.summary,
            payload={"reason": verdict.reason},
        )


for _server in VITALS_SERVERS:
    _ = register(ServerVitalsCheck(_server))
