"""LB1: the two stream-flow files behind the map's gauge charts.

``layer1.flow.forecast`` watches the National Water Model file and ``layer1.flow.observed`` the
USGS one. Both judge the time since the newest file was written. A new observations file can still
hold few readings, so that check also counts the gauges that reported lately. It never judges one
gauge, because more than half have no flow readings at all.
"""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, Literal

from typing_extensions import override

from .. import stream_files  # noqa: TID252  file convention
from ..config import (  # noqa: TID252  file convention
    BACKEND_PRODUCT_CADENCE_S,
    BACKEND_SOURCE,
    STREAM_FAIL_S,
    STREAM_MIN_GAUGES,
    STREAM_RECENT_H,
    STREAM_WARN_S,
)
from ..errors import humanize_error  # noqa: TID252  file convention
from ..registry import register  # noqa: TID252  file convention
from .base import Check, CheckResult, utcnow
from .helpers import headroom
from .transports import CheckContext

Status = Literal["pass", "warn", "fail", "error"]

FORECAST_CHECK_ID: Final = "layer1.flow.forecast"
OBSERVED_CHECK_ID: Final = "layer1.flow.observed"
# Far enough back to give the true age of a stall.
FORECAST_SEARCH_H: Final = 24


@dataclass(frozen=True)
class Finding:
    """What one file showed."""

    written: datetime
    what: str
    problem: str = ""
    payload: dict[str, object] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)


def age_status(age_s: float) -> Status:
    """Judge the time since a file was written."""
    if age_s > STREAM_FAIL_S:
        return "fail"
    return "warn" if age_s > STREAM_WARN_S else "pass"


class _StreamFileCheck(Check):
    """What the two checks share: reading a file within a limit, and judging its age."""

    stage = "LB1"

    def __init__(self) -> None:
        self.source_tag, self.source_label = BACKEND_SOURCE
        self.cadence_s = max(60, int(BACKEND_PRODUCT_CADENCE_S))

    @abstractmethod
    async def look(self, now: datetime) -> Finding:
        """Read the newest file."""

    @override
    async def run(self, ctx: CheckContext) -> CheckResult:
        """Read the newest file and judge it.

        Args:
            ctx: The scheduler's transports, unused by a filesystem read.

        Returns:
            Pass, warn, or fail for the file, or an error if the archive can't be read.
        """
        now = utcnow()
        try:
            found = await self.look(now)
        except TimeoutError:
            limit = f"{stream_files.FS_TIMEOUT_S:g} s"
            return self._result(now, "error", f"no answer from the archive within {limit}")
        except FileNotFoundError:
            return self._result(now, "fail", "no file in the last day")
        except stream_files.BadStreamFileError as e:
            return self._result(now, "fail", f"the file is damaged: {e}")
        except OSError as e:
            return self._result(now, "error", f"the archive can't be read: {humanize_error(e)}")
        age = (now - found.written).total_seconds()
        status = age_status(age)
        if found.problem and status == "pass":
            status = "warn"
        parts = [found.what, f"written {age / 60:.0f} min ago", found.problem]
        result = self._result(now, status, ", ".join(part for part in parts if part))
        result.payload = {
            "age_s": round(age, 1),
            "written": found.written.isoformat(),
            "warn_s": STREAM_WARN_S,
            "fail_s": STREAM_FAIL_S,
            **found.payload,
        }
        result.metrics["age_s"] = age
        result.metrics["headroom"] = headroom(age, STREAM_FAIL_S)
        result.metrics.update(found.metrics)
        return result

    def _result(self, started: datetime, status: Status, summary: str) -> CheckResult:
        return CheckResult(
            check_id=self.id,
            target=self.target,
            stage=self.stage,
            status=status,
            started_at=started,
            finished_at=utcnow(),
            summary=summary,
        )


class StreamForecastCheck(_StreamFileCheck):
    """The National Water Model's newest forecast."""

    id = FORECAST_CHECK_ID
    target = "stream_forecast"

    @override
    async def look(self, now: datetime) -> Finding:
        """Read the newest whole forecast of the last day.

        Args:
            now: The current time.

        Returns:
            What it showed.
        """
        forecast = await stream_files.newest_forecast(
            now, now, FORECAST_SEARCH_H, stream_files.CHECK_IO
        )
        reaches = len(forecast.table.rows)
        return Finding(
            forecast.table.written,
            f"{forecast.run:%HZ} run with {reaches} reaches",
            payload={"run": forecast.run.isoformat(), "reaches": reaches},
            metrics={"reaches": float(reaches)},
        )


class StreamObservedCheck(_StreamFileCheck):
    """The USGS gauges' newest readings."""

    id = OBSERVED_CHECK_ID
    target = "stream_observed"

    @override
    async def look(self, now: datetime) -> Finding:
        """Read the newest observations and count the gauges that reported lately.

        Args:
            now: The current time.

        Returns:
            What they showed.
        """
        table = await stream_files.newest_observed(now, stream_files.CHECK_IO)
        gauges = len(table.rows)
        count = stream_files.reporting(table, STREAM_RECENT_H)
        few = count < STREAM_MIN_GAUGES
        return Finding(
            table.written,
            f"{count} of {gauges} gauges reported in {STREAM_RECENT_H} h",
            problem=f"fewer than {STREAM_MIN_GAUGES} gauges" if few else "",
            payload={"gauges": gauges, "reporting": count, "min_reporting": STREAM_MIN_GAUGES},
            metrics={"reporting": float(count)},
        )


if stream_files.available():
    register(StreamForecastCheck())
    register(StreamObservedCheck())
