"""Read the facts that could take long: local filesystems, failed units, and pending reboots.

They run in a thread of their own. If a local disk or systemd stops answering, that thread waits
and the samples go on without these facts.
"""

import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional

from host_vitals.counters import read_text, shorten, unescape
from host_vitals.minute import MAX_ITEMS, MAX_NAMES, MINUTE_S, Row

LOG = logging.getLogger("host_vitals")

LOCAL_TYPES = frozenset({"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "jfs", "f2fs"})
# A path below one of these can't be reached without asking a server or starting a mount.
REMOTE_PREFIXES = ("nfs", "cifs", "smb", "autofs", "fuse", "ceph", "9p", "afs", "lustre")
SYSTEMCTL_EVERY_S = 300
SYSTEMCTL_TIMEOUT_S = 20
STALE_S = 900
FAILED_UNITS = (
    "systemctl",
    "list-units",
    "--state=failed",
    "--no-legend",
    "--no-pager",
    "--plain",
)
REBOOT_FLAG = Path("/run/reboot-required")


class Space(NamedTuple):
    """The size of a filesystem in bytes, and its inodes."""

    total: int
    free: int
    available: int
    inodes: int
    inodes_free: int


def ask_space(path: str) -> Space:
    """Ask for the size of the filesystem at a path. It can hang, so ask only local ones."""
    # As bytes, since a str outside ASCII fails when the service runs in the C locale.
    found = os.statvfs(path.encode("utf-8", "replace"))
    return Space(
        found.f_blocks * found.f_frsize,
        found.f_bfree * found.f_frsize,
        found.f_bavail * found.f_frsize,
        found.f_files,
        found.f_ffree,
    )


def ask_failed_units() -> Optional[List[str]]:
    """List the systemd units that failed, or return None if systemd doesn't answer."""
    try:
        done = subprocess.run(  # noqa: S603  fixed command
            FAILED_UNITS,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            timeout=SYSTEMCTL_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    # Some versions put a dot before the name.
    names = [line.replace("\u25cf", " ").split()[:1] for line in lines]
    return [name[0][:100] for name in names if name]


def local_mounts(text: str) -> List[str]:
    """Pick the local filesystems from /proc/self/mounts.

    Args:
        text: The contents of that file.

    Returns:
        One mount path for each local device. Paths that lie below a remote mount are left out,
        since looking them up would ask the server.
    """
    by_device: Dict[str, str] = {}
    remote = []
    local = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        path = unescape(fields[1])
        if fields[2].startswith(REMOTE_PREFIXES):
            remote.append(path.rstrip("/") + "/")
        elif fields[2] in LOCAL_TYPES:
            local.append((fields[0], path))
    for device, path in local:
        if any((path + "/").startswith(prefix) for prefix in remote):
            continue
        # A bind mount shows the same device again, usually at a longer path.
        if device not in by_device or len(path) < len(by_device[device]):
            by_device[device] = path
    return sorted(by_device.values())


def describe_space(space: Space) -> Dict[str, float]:
    """Turn sizes into what a person watches, counting used space as df does."""
    used = space.total - space.free
    reachable = used + space.available
    figures = {"free_gb": round(space.available / 1e9, 1)}
    if reachable:
        figures["used_pct"] = round(100 * used / reachable, 1)
    # btrfs and some others have no fixed number of inodes and report 0.
    if space.inodes:
        figures["inodes_pct"] = round(100 * (1 - space.inodes_free / space.inodes), 1)
    return figures


class SlowFacts:
    """The latest slow facts, refreshed by a thread and read by the sampler."""

    def __init__(
        self,
        proc: Path,
        space: Callable[[str], Space] = ask_space,
        failed_units: Callable[[], Optional[List[str]]] = ask_failed_units,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Set up the reader without reading anything yet.

        Args:
            proc: The proc filesystem.
            space: Returns a filesystem's size.
            failed_units: Returns the failed units, or None if unknown.
            clock: Returns monotonic seconds.
        """
        self._proc = proc
        self._space = space
        self._failed_units = failed_units
        self._clock = clock
        self._lock = threading.Lock()
        self._facts: Row = {}
        self._read_at = 0.0
        self._units: Optional[List[str]] = None
        self._units_due = 0.0

    def refresh(self) -> None:
        """Read the facts once. This can hang."""
        spaces = {}
        for path in local_mounts(read_text(self._proc / "self" / "mounts")):
            try:
                spaces[shorten(path)] = describe_space(self._space(path))
            except OSError as error:
                LOG.debug("no size for %s: %s", path, error)

        def fullness(path: str) -> float:
            # A filesystem without free inodes is as full as one without free space.
            return max(spaces[path].get(name, 0.0) for name in ("used_pct", "inodes_pct"))

        fullest = sorted(spaces, key=fullness, reverse=True)
        facts: Row = {"reboot_needed": REBOOT_FLAG.exists()}
        if spaces:
            facts["filesystems"] = {path: spaces[path] for path in fullest[:MAX_ITEMS]}
        if len(spaces) > MAX_ITEMS:
            facts["filesystems_seen"] = float(len(spaces))
        if self._clock() >= self._units_due:
            # Hand over the disks first, since systemd can take many seconds to answer.
            self._publish(facts)
            self._units = self._failed_units()
            self._units_due = self._clock() + SYSTEMCTL_EVERY_S
        self._publish(facts)

    def _publish(self, facts: Row) -> None:
        """Make the facts the latest ones, with the last answer about failed units."""
        if self._units is not None:
            facts = dict(facts, failed_units=self._units[:MAX_NAMES])
        with self._lock:
            self._facts = facts
            self._read_at = self._clock()

    def latest(self) -> Row:
        """Return the last facts, or none if they are too old to be true."""
        with self._lock:
            if self._facts and self._clock() - self._read_at <= STALE_S:
                return dict(self._facts)
        return {}

    def refresh_until(self, stop: threading.Event) -> None:
        """Refresh the facts once a minute until told to stop."""
        while not stop.is_set():
            try:
                self.refresh()
            except Exception:
                # This thread must outlive any surprise, since nothing would restart it.
                LOG.exception("reading the slow facts failed")
            _ = stop.wait(MINUTE_S)
