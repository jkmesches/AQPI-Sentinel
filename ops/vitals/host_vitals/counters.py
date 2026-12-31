"""Read the kernel's counters from /proc and turn two readings into rates.

Nothing here opens a path on a mounted filesystem. NFS figures come from /proc/self/mountstats,
which the kernel answers by itself, so a stalled NFS server can't hold up a reading.
"""

import logging
import os
import re
from collections import Counter
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, TypeVar
from zlib import crc32

LOG = logging.getLogger("host_vitals")

T = TypeVar("T")
Numbers = Dict[str, float]
Counts = Dict[str, int]

# Sentinel refuses a row with a longer name in it.
MAX_NAME = 200
SECTOR_BYTES = 512
MB = 1e6
WHOLE_DISK = re.compile(r"(sd[a-z]+|hd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+|mmcblk\d+)$")
# A virtual machine can have a partition (xvda1) without its whole disk.
PARTITION = re.compile(r"(sd[a-z]+|hd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+|mmcblk\d+)p?\d+$")
VIRTUAL_NIC = re.compile(r"(lo|veth.*|docker.*|br-.*|virbr.*|vnet.*|cali.*|cni.*|flannel.*)$")
NFS_DEVICE = re.compile(r"device \S+ mounted on (\S+) with fstype (nfs4?)(\s|$)")
CPU_FIELDS = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")
DISK_FIELDS = (
    "reads",
    "reads_merged",
    "read_sectors",
    "read_ms",
    "writes",
    "writes_merged",
    "write_sectors",
    "write_ms",
    "in_flight",
    "busy_ms",
    "queue_ms",
)


class Reading(NamedTuple):
    """One look at a server, with its running counters and its current levels."""

    at: float  # monotonic seconds
    levels: Numbers
    totals: Counts
    disks: Dict[str, Counts]
    nfs: Dict[str, Counts]
    network: Dict[str, Counts]
    blocked_names: Dict[str, int]


class Sample(NamedTuple):
    """What a server did between two readings."""

    values: Numbers
    groups: Dict[str, Dict[str, Numbers]]
    blocked_names: Dict[str, int]


def read_text(path: Path) -> str:
    """Return a file's text, or nothing if this kernel or account can't read it."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def unescape(path: str) -> str:
    r"""Undo the kernel's octal escapes in a mount path (e.g., \040 for a space)."""
    plain = re.sub(r"\\([0-7]{3})", lambda found: chr(int(found.group(1), 8)), path)
    return re.sub(r"[\x00-\x1f]", "?", plain)


def shorten(name: str) -> str:
    """Cut a long name to what Sentinel takes, with a checksum that keeps two of them apart."""
    if len(name) <= MAX_NAME:
        return name
    return f"{name[: MAX_NAME - 9]}~{crc32(name.encode('utf-8', 'replace')):08x}"


def _parsed(parse: Callable[[str], Dict[str, T]], path: Path) -> Dict[str, T]:
    """Read and parse a file, or return nothing if it's missing or has an unknown layout."""
    text = read_text(path)
    try:
        return parse(text)
    except (ValueError, LookupError) as error:
        LOG.debug("can't parse %s: %s", path, error)
        return {}


def _parse_memory(text: str) -> Counts:
    """Parse /proc/meminfo into kB by name."""
    found = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        fields = rest.split()
        if fields and fields[0].isdigit():
            found[name] = int(fields[0])
    return found


def _parse_disks(text: str) -> Dict[str, Counts]:
    """Parse /proc/diskstats, keeping whole disks and partitions that have no whole disk."""
    rows = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 3 + len(DISK_FIELDS):
            rows[fields[2]] = dict(zip(DISK_FIELDS, map(int, fields[3:])))
            # A level, which may fall between two readings where a counter can't.
            del rows[fields[2]]["in_flight"]
    kept = {}
    for name, counts in rows.items():
        part = PARTITION.match(name)
        orphan = part is not None and part.group(1) not in rows
        if WHOLE_DISK.match(name) or orphan:
            kept[name] = counts
    return kept


def _parse_nfs(text: str) -> Dict[str, Counts]:
    """Parse /proc/self/mountstats into one set of counters for each NFS mount."""
    mounts: Dict[str, Counts] = {}
    current: Optional[Counts] = None
    in_operations = False
    for line in text.splitlines():
        if line.startswith("device "):
            found = NFS_DEVICE.match(line)
            current = Counter() if found else None
            in_operations = False
            if found and current is not None:
                # Mounts of one export share the kernel's counters, so don't add them up.
                mounts[shorten(unescape(found.group(1)))] = current
                current["v4"] = int(found.group(2) == "nfs4")
        elif current is not None:
            name, _, rest = line.strip().partition(":")
            if in_operations:
                _add_operation(current, rest.split())
            else:
                _add_transfer(current, name, rest.split())
            in_operations = in_operations or name == "per-op statistics"
    return mounts


def _add_transfer(counts: Counts, name: str, fields: List[str]) -> None:
    """Add a mount's bytes or one of its connections to the mount's counters."""
    if name == "bytes" and len(fields) >= 6:
        counts["read_bytes"] = int(fields[4])
        counts["write_bytes"] = int(fields[5])
    elif name == "xprt" and len(fields) >= 8 and fields[0] == "tcp":
        # A mount with several connections has a line for each.
        counts["sends"] += int(fields[6])
        counts["replies"] += int(fields[7])


def _add_operation(counts: Counts, fields: List[str]) -> None:
    """Add one kind of request (e.g., READ) to a mount's counters."""
    if len(fields) >= 8:
        for index, key in ((0, "ops"), (1, "sent"), (2, "timeouts")):
            counts[key] += int(fields[index])
        for index, key in ((5, "queue_ms"), (6, "rtt_ms"), (7, "total_ms")):
            counts[key] += int(fields[index])


def _parse_network(text: str) -> Dict[str, Counts]:
    """Parse /proc/net/dev, leaving out the loopback and virtual interfaces."""
    cards = {}
    for line in text.splitlines():
        name, colon, rest = line.partition(":")
        fields = rest.split()
        if colon and len(fields) >= 12 and not VIRTUAL_NIC.match(name.strip()):
            cards[name.strip()] = {
                "rx_bytes": int(fields[0]),
                "tx_bytes": int(fields[8]),
                "errors": int(fields[2]) + int(fields[10]),
                "drops": int(fields[3]) + int(fields[11]),
            }
    return cards


def _parse_pressure(kind: str, text: str) -> Counts:
    """Parse one /proc/pressure file into microseconds stalled."""
    found = {}
    for line in text.splitlines():
        total = re.match(r"(some|full) .*total=(\d+)", line)
        if total:
            found[f"psi_{kind}_{total.group(1)}"] = int(total.group(2))
    return found


def _parse_retransmits(text: str) -> Counts:
    """Find the count of resent TCP segments in /proc/net/snmp."""
    lines = [line.split() for line in text.splitlines() if line.startswith("Tcp:")]
    if len(lines) == 2 and "RetransSegs" in lines[0]:
        return {"tcp_retrans": int(lines[1][lines[0].index("RetransSegs")])}
    return {}


def _parse_nfs_server(text: str) -> Counts:
    """Parse the NFS server's counters, which are there only on a server that exports."""
    found = {}
    for line in text.splitlines():
        fields = line.split()
        if fields[:1] == ["io"] and len(fields) >= 3:
            found["nfsd_read_bytes"] = int(fields[1])
            found["nfsd_write_bytes"] = int(fields[2])
        elif fields[:1] == ["rpc"] and len(fields) >= 3:
            found["nfsd_calls"] = int(fields[1])
            found["nfsd_bad_calls"] = int(fields[2])
    return found


def _read_blocked(proc: Path) -> Dict[str, int]:
    """Count the processes in uninterruptible sleep by name."""
    names: Dict[str, int] = Counter()
    with os.scandir(str(proc)) as entries:
        numbers = [entry.name for entry in entries if entry.name.isdigit()]
    for number in numbers:
        # A process that ended since the listing reads as nothing.
        head, _, tail = read_text(proc / number / "stat").rpartition(")")
        if tail.split()[:1] == ["D"]:
            name = head.partition("(")[2]
            # Kernel workers are kworker/3:1-events and so on, one name for each.
            names[re.sub(r"[/:].*|[\x00-\x1f\ufffd]", "", name) or "unnamed"] += 1
    return dict(names)


def _parse_load(text: str) -> Numbers:
    """Parse /proc/loadavg."""
    load = text.split()
    if len(load) < 4:
        return {}
    return {"load1": float(load[0]), "tasks": float(load[3].partition("/")[2])}


def _parse_uptime(text: str) -> Numbers:
    """Parse /proc/uptime."""
    return {"uptime_s": float(text.split(maxsplit=1)[0])} if text.split() else {}


def _memory_levels(text: str) -> Numbers:
    """Turn /proc/meminfo into the use of memory and swap."""
    levels: Numbers = {}
    memory = _parse_memory(text)
    total, available = memory.get("MemTotal", 0), memory.get("MemAvailable")
    if total and available is not None:
        levels["mem_total_mb"] = total / 1024
        levels["mem_used_pct"] = 100 * (total - available) / total
    if memory.get("SwapTotal"):
        levels["swap_used_pct"] = 100 * (1 - memory.get("SwapFree", 0) / memory["SwapTotal"])
    for name, key in (("Dirty", "mem_dirty_mb"), ("Writeback", "mem_writeback_mb")):
        if name in memory:
            levels[key] = memory[name] / 1024
    return levels


def _parse_cpu_times(text: str) -> Counts:
    """Parse the time that all cores together spent in each state from /proc/stat."""
    for line in text.splitlines():
        fields = line.split()
        if fields[:1] == ["cpu"]:
            return {"cpu_" + name: int(value) for name, value in zip(CPU_FIELDS, fields[1:])}
    return {}


def _parse_stat_levels(text: str) -> Numbers:
    """Parse the core count and the tasks waiting on disks from /proc/stat."""
    levels: Numbers = {}
    cores = len(re.findall(r"^cpu\d", text, re.MULTILINE))
    if cores:
        levels["cores"] = float(cores)
    blocked = re.search(r"^procs_blocked (\d+)", text, re.MULTILINE)
    if blocked:
        levels["io_waiting"] = float(blocked.group(1))
    return levels


def read_counters(proc: Path, at: float) -> Reading:
    """Take one reading.

    Args:
        proc: The proc filesystem, /proc outside of tests.
        at: The monotonic time of the reading in seconds.

    Returns:
        The counters and levels that this server has. Missing ones are left out.
    """
    levels = _parsed(_parse_stat_levels, proc / "stat")
    levels.update(_parsed(_parse_load, proc / "loadavg"))
    levels.update(_parsed(_parse_uptime, proc / "uptime"))
    levels.update(_parsed(_memory_levels, proc / "meminfo"))
    totals = _parsed(_parse_cpu_times, proc / "stat")
    for kind in ("cpu", "memory", "io"):
        totals.update(_parse_pressure(kind, read_text(proc / "pressure" / kind)))
    totals.update(_parsed(_parse_retransmits, proc / "net" / "snmp"))
    totals.update(_parsed(_parse_nfs_server, proc / "net" / "rpc" / "nfsd"))
    blocked = _read_blocked(proc)
    levels["blocked"] = float(sum(blocked.values()))
    return Reading(
        at=at,
        levels=levels,
        totals=totals,
        disks=_parsed(_parse_disks, proc / "diskstats"),
        nfs=_parsed(_parse_nfs, proc / "self" / "mountstats"),
        network=_parsed(_parse_network, proc / "net" / "dev"),
        blocked_names=blocked,
    )


def growth(before: Counts, after: Counts) -> Optional[Counts]:
    """Return how much each counter grew, or None if any went back (a reset or a new mount)."""
    grown = {name: after[name] - before[name] for name in after if name in before}
    if any(change < 0 for change in grown.values()):
        return None
    return grown


def _cpu_rates(grown: Counts) -> Numbers:
    """Turn CPU time into percent of all cores."""
    times = {name: grown.get("cpu_" + name, 0) for name in CPU_FIELDS}
    whole = sum(times.values())
    if not whole:
        return {}
    return {
        "cpu_user_pct": 100 * (times["user"] + times["nice"]) / whole,
        "cpu_system_pct": 100 * (times["system"] + times["irq"] + times["softirq"]) / whole,
        "cpu_iowait_pct": 100 * times["iowait"] / whole,
        "cpu_steal_pct": 100 * times["steal"] / whole,
    }


def _server_rates(before: Reading, after: Reading) -> Numbers:
    """Turn the server's own counters into rates."""
    seconds = after.at - before.at
    rates: Numbers = {}
    # CPU counters can step back a little on some kernels, and that shouldn't lose the rest.
    for prefix in ("cpu_", "psi_", "tcp_", "nfsd_"):
        old = {name: n for name, n in before.totals.items() if name.startswith(prefix)}
        new = {name: n for name, n in after.totals.items() if name.startswith(prefix)}
        grown = growth(old, new)
        if not grown:
            continue
        if prefix == "cpu_":
            rates.update(_cpu_rates(grown))
        for name, change in grown.items():
            if prefix == "psi_":
                rates[name + "_pct"] = min(100.0, change / (seconds * 1e6) * 100)
            elif name.endswith("_bytes"):
                rates[name[: -len("bytes")] + "mb_s"] = change / MB / seconds
            elif name == "nfsd_calls":
                rates["nfsd_calls_s"] = change / seconds
            elif prefix != "cpu_":
                rates[name + "_total"] = float(change)
    return rates


def _disk_rates(grown: Counts, seconds: float) -> Numbers:
    """Turn one disk's counters into throughput, delay, and use."""
    rates = {
        "read_mb_s": grown["read_sectors"] * SECTOR_BYTES / MB / seconds,
        "write_mb_s": grown["write_sectors"] * SECTOR_BYTES / MB / seconds,
        "busy_pct": min(100.0, grown["busy_ms"] / (seconds * 10)),
        "queue": grown["queue_ms"] / (seconds * 1000),
    }
    if grown["reads"]:
        rates["read_ms"] = grown["read_ms"] / grown["reads"]
    if grown["writes"]:
        rates["write_ms"] = grown["write_ms"] / grown["writes"]
    return rates


def _nfs_rates(grown: Counts, seconds: float) -> Numbers:
    """Turn one mount's counters into throughput and delay."""
    ops = grown.get("ops", 0)
    rates = {
        "ops_s": ops / seconds,
        "read_mb_s": grown.get("read_bytes", 0) / MB / seconds,
        "write_mb_s": grown.get("write_bytes", 0) / MB / seconds,
        "retrans_total": float(max(0, grown.get("sent", 0) - ops)),
        "timeouts_total": float(grown.get("timeouts", 0)),
    }
    if ops:
        rates["queue_ms"] = grown["queue_ms"] / ops
        rates["rtt_ms"] = grown["rtt_ms"] / ops
        rates["total_ms"] = grown["total_ms"] / ops
    return rates


def _network_rates(grown: Counts, seconds: float) -> Numbers:
    """Turn one network card's counters into throughput and faults."""
    return {
        "rx_mb_s": grown["rx_bytes"] / MB / seconds,
        "tx_mb_s": grown["tx_bytes"] / MB / seconds,
        "errors_total": float(grown["errors"]),
        "drops_total": float(grown["drops"]),
    }


def compare(before: Reading, after: Reading) -> Sample:
    """Work out what a server did between two readings.

    Args:
        before: The earlier reading.
        after: The later reading.

    Returns:
        The levels of the later reading with the rates between the two. A device that appeared
        or whose counters were reset in between is left out.

    Raises:
        ValueError: If the readings aren't in order.
    """
    seconds = after.at - before.at
    if seconds <= 0:
        raise ValueError("the second reading must come after the first")
    groups: Dict[str, Dict[str, Numbers]] = {"disks": {}, "nfs": {}, "network": {}}
    for group, old, new, rate in (
        ("disks", before.disks, after.disks, _disk_rates),
        ("nfs", before.nfs, after.nfs, _nfs_rates),
        ("network", before.network, after.network, _network_rates),
    ):
        for name in new:
            grown = growth(old[name], new[name]) if name in old else None
            if grown:
                groups[group][name] = rate(grown, seconds)
    values = dict(after.levels)
    values.update(_server_rates(before, after))
    return Sample(values, groups, after.blocked_names)
