"""The servers that may push vital signs, read from SENTINEL_VITALS_SERVERS.

A server has a number and a name. The number is public: it is in the check ids, the alarms, and
the timeline. The name is private and leaves Sentinel only through routes that need a login.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

MAX_NUMBER = 999
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Server:
    """One server that may push.

    Attributes:
        number: Its public number, 1 to 999. The stored rows are kept under it.
        name: Its private name.
        token_sha256: The SHA-256 of its token, in lowercase hex.
    """

    number: int
    name: str
    token_sha256: str = field(repr=False)

    @property
    def label(self) -> str:
        """The neutral name shown where no login is needed."""
        return f"Server {self.number}"


def parse_servers(text: str) -> tuple[tuple[Server, ...], tuple[str, ...]]:
    """Read the setting, leaving out the entries that can't be used.

    A bad entry is left out and reported, so that a typo in one never stops Sentinel or the other
    servers. Entries that share a number, a name, or a token are all left out, because there is no
    telling which one was meant.

    Args:
        text: Entries of `number:name:sha256`, separated by commas or white space.

    Returns:
        The servers by number, and one sentence per problem. The sentences give an entry's place
        in the list and never its text, which could be a token pasted in place of its hash.
    """
    parsed: list[tuple[int, Server]] = []
    problems: list[str] = []
    for place, entry in enumerate(text.replace(",", " ").split(), start=1):
        server = _parse_entry(entry)
        if server is None:
            problems.append(f"entry {place} is not number:name:sha256")
        else:
            parsed.append((place, server))
    numbers = Counter(s.number for _, s in parsed)
    names = Counter(s.name.lower() for _, s in parsed)
    tokens = Counter(s.token_sha256 for _, s in parsed)
    good = []
    for place, server in parsed:
        shared = [
            what
            for what, count in (
                ("number", numbers[server.number]),
                ("name", names[server.name.lower()]),
                ("token", tokens[server.token_sha256]),
            )
            if count > 1
        ]
        if shared:
            problems.append(f"entry {place} has the same {' and '.join(shared)} as another entry")
        else:
            good.append(server)
    return tuple(sorted(good, key=_number)), tuple(problems)


def find_server(servers: Sequence[Server], token: str) -> Server | None:
    """Return the server whose token this is, or None."""
    digest = hashlib.sha256(token.encode("utf-8", "surrogateescape")).hexdigest()
    found = None
    for server in servers:
        if hmac.compare_digest(digest, server.token_sha256):
            found = server
    return found


def _parse_entry(entry: str) -> Server | None:
    parts = entry.split(":")
    if len(parts) != 3:
        return None
    number, name, digest = parts[0], parts[1], parts[2].lower()
    if not (number.isascii() and number.isdigit() and len(number) <= len(str(MAX_NUMBER))):
        return None
    if int(number) < 1 or not _NAME.fullmatch(name) or not _SHA256.fullmatch(digest):
        return None
    return Server(int(number), name, digest)


def _number(server: Server) -> int:
    return server.number
