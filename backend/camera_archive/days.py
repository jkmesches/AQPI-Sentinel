"""Which days' pictures are kept: the ones with a flood alert, and the ones nobody checked."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

ALL_HOURS = frozenset(range(24))


@dataclass(frozen=True)
class DayRecord:
    """What is known of one UTC day's flood alerts.

    Attributes:
        alerts: The kinds of flood alert that were in effect, such as "Flood Watch".
        hours: The UTC hours in which the alerts were looked up.
    """

    alerts: frozenset[str] = frozenset()
    hours: frozenset[int] = frozenset()

    @property
    def ordinary(self) -> bool:
        """Whether the alerts were looked up in each hour and there were none."""
        return not self.alerts and self.hours >= ALL_HOURS

    def checked(self, hour: int, alerts: frozenset[str]) -> DayRecord:
        """Add one look-up.

        Args:
            hour: The UTC hour of the look-up, 0 to 23.
            alerts: The alerts in effect then.

        Returns:
            The record with both added.
        """
        return DayRecord(self.alerts | alerts, self.hours | {hour})

    def to_json(self) -> str:
        """Write the record as the text of its file."""
        return json.dumps({"alerts": sorted(self.alerts), "hours": sorted(self.hours)}) + "\n"


def read_record(text: str) -> DayRecord:
    """Read a record back.

    Args:
        text: What `to_json` wrote.

    Returns:
        The record.

    Raises:
        ValueError: If the text is anything else, so that a damaged record can't pass for an
            ordinary day.
    """
    body = json.loads(text)
    parts = body if isinstance(body, dict) else {}
    alerts, hours = parts.get("alerts"), parts.get("hours")
    if not isinstance(alerts, list) or not all(isinstance(a, str) for a in alerts):
        raise ValueError("a day's record has no list of alerts")
    if not isinstance(hours, list) or not all(type(h) is int and h in ALL_HOURS for h in hours):
        raise ValueError("a day's record has no list of hours")
    return DayRecord(frozenset(alerts), frozenset(hours))


def flood_alerts(reply: object, office: str, now: datetime) -> frozenset[str]:
    """Find the flood alerts that are in effect.

    Args:
        reply: The National Weather Service's active alerts, as GeoJSON.
        office: The forecast office whose alerts count, as `senderName` has it.
        now: The current time, with a zone.

    Returns:
        The kinds of alert, such as "Coastal Flood Advisory". An alert for later isn't in it yet.

    Raises:
        ValueError: If the reply isn't a list of alerts.
    """
    try:
        alerts = _listed(reply)
        return frozenset(
            alert["event"]
            for alert in alerts
            if alert["senderName"] == office
            and "flood" in alert["event"].lower()
            and alert.get("messageType") != "Cancel"
            and _in_effect(alert, now)
        )
    except (KeyError, TypeError, AttributeError) as err:
        raise ValueError(f"the alerts can't be read: {err!r}") from err


def _listed(reply: object) -> list[Mapping[str, Any]]:
    """Take the alerts out of a reply. One without a list isn't the same as one with none."""
    features = reply.get("features") if isinstance(reply, dict) else None
    if not isinstance(features, list):
        raise TypeError("there is no list of alerts")
    # The service gives its long lists page by page. A part of one could lack the flood alert.
    if reply.get("pagination"):
        raise TypeError("the list goes on in another page")
    return [feature["properties"] for feature in features]


def _in_effect(alert: Mapping[str, Any], now: datetime) -> bool:
    """Whether an alert has begun and not ended. Some have no end, and then expire."""
    begins = alert.get("onset") or alert["effective"]
    ends = alert.get("ends") or alert["expires"]
    return datetime.fromisoformat(begins) <= now <= datetime.fromisoformat(ends)
