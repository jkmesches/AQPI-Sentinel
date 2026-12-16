"""The Radome checks' real I/O: a TLS handshake and a capped, deadlined HTTP body.

Run directly (no DB, no network beyond 127.0.0.1):

    python validation_tests/test_radome_io.py

test_radome_status.py runs the checks against a fake transport. This file runs
the code underneath it for real. certificate_expiry handshakes with a local
TLS server holding certificates made here, so its verification can't be
switched off unnoticed. HttpClient.get_bounded reads bodies from an httpx mock
transport, which streams through the same client code: a large body and a
compressed one that expands stay near the cap in memory, and a body that
trickles in ends at the status check's deadline.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import http.server
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
from functools import partial
import tracemalloc
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typing_extensions import override

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SENTINEL_PROFILE"] = "xqpi"
os.environ.pop("SENTINEL_BACKEND_ROOT", None)
os.environ["SENTINEL_RADOME_URL"] = "https://radome.example.test"
os.environ["SENTINEL_RADOME_TOKEN"] = "io-test-token"
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

from backend.checks import layer0_radome as l0r  # noqa: E402  after the env is set
from backend.checks.transports.http import HttpClient  # noqa: E402  after the env is set

if TYPE_CHECKING:
    from backend.checks.transports import CheckContext

failures: list[str] = []
RUN_TIMEOUT_S = 15.0
WORK = Path(tempfile.mkdtemp(prefix="radome-io-"))


def check(label: str, cond: bool, detail: str = "") -> None:
    """Print one assertion and record a failure."""
    print(f"  {'ok  ' if cond else 'FAIL'}  {label}" + (f"  — {detail}" if detail else ""))
    if not cond:
        failures.append(label)


def raised(fn: Callable[[], object]) -> BaseException | None:
    """Run fn and return what it raised, or None."""
    try:
        fn()
    except Exception as e:  # noqa: BLE001  the test inspects whatever it was
        return e
    return None


def make_pki(leaf_not_after: datetime) -> tuple[Path, Path, Path]:
    """A throwaway CA and a localhost leaf it signs, as PEM files in WORK.

    Returns:
        The CA certificate, the leaf certificate, and the leaf key.
    """
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "radome io test CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now + timedelta(days=400))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(leaf_not_after)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    tag = f"{leaf_not_after:%Y%m%d%H%M%S}"
    paths = WORK / f"ca-{tag}.pem", WORK / f"leaf-{tag}.pem", WORK / f"key-{tag}.pem"
    paths[0].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    paths[1].write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    paths[2].write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return paths


class TlsServer:
    """A TLS server on 127.0.0.1 that completes handshakes and closes, on its own thread."""

    def __init__(self, cert: Path, key: Path) -> None:
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert, key)
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not self.stop.is_set():  # service loop, ended by close()
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            conn.settimeout(5.0)
            try:
                with self.context.wrap_socket(conn, server_side=True):
                    pass
            except (ssl.SSLError, OSError):
                conn.close()

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=5.0)
        self.sock.close()


def test_certificate_expiry() -> None:
    """The handshake verifies the chain and the name, and reads notAfter."""
    print("certificate_expiry against a local TLS server:")
    not_after = (datetime.now(UTC) + timedelta(days=90)).replace(microsecond=0)
    ca, leaf, key = make_pki(not_after)
    trusted = ssl.create_default_context(cafile=str(ca))
    server = TlsServer(leaf, key)
    try:
        got = l0r.certificate_expiry("localhost", server.port, trusted)
        check("a trusted certificate gives its notAfter", got == not_after, f"{got} vs {not_after}")
        e = raised(lambda: l0r.certificate_expiry("localhost", server.port))
        check(
            "the system's trust refuses the test CA",
            isinstance(e, ssl.SSLCertVerificationError),
            repr(e),
        )
        check(
            "and the reason reads as a verification failure",
            e is not None and "failed verification" in l0r.failure_reason(e),
            l0r.failure_reason(e) if e else "",
        )
        e = raised(lambda: l0r.certificate_expiry("127.0.0.1", server.port, trusted))
        check(
            "a name the certificate doesn't hold is refused",
            isinstance(e, ssl.SSLCertVerificationError),
            repr(e),
        )
    finally:
        server.close()
    expired_at = datetime.now(UTC) - timedelta(hours=1)
    ca, leaf, key = make_pki(expired_at)
    server = TlsServer(leaf, key)
    try:
        e = raised(
            lambda: l0r.certificate_expiry(
                "localhost", server.port, ssl.create_default_context(cafile=str(ca))
            )
        )
        reason = l0r.failure_reason(e) if e else ""
        check("an expired certificate is refused, and says so", "expired" in reason, reason)
    finally:
        server.close()


async def chunks(data: bytes, size: int = 65_536) -> AsyncIterator[bytes]:
    """Stream `data` in network-sized pieces, as a socket would deliver it.

    A mock response built from plain bytes is read whole when it is made, so
    it can't stand in for a body that arrives over time.
    """
    for start in range(0, len(data), size):
        await asyncio.sleep(0)
        yield data[start : start + size]


def mock_client(handler: Callable[[httpx.Request], httpx.Response]) -> HttpClient:
    """The shared client, sending through an httpx mock transport."""
    client = HttpClient()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))  # noqa: SLF001  the test swaps the transport
    return client


def bounded(client: HttpClient, max_bytes: Any) -> Any:
    """One get_bounded call, with a timeout. `max_bytes` is Any for the bad-value cases."""

    async def go() -> Any:
        try:
            return await asyncio.wait_for(
                client.get_bounded("https://radome.example.test/status", max_bytes), RUN_TIMEOUT_S
            )
        finally:
            await client.aclose()

    return asyncio.run(go())


def test_get_bounded() -> None:
    """The body stops at the cap, compressed or not, and the counters stay true."""
    print("\nHttpClient.get_bounded:")
    small = mock_client(lambda req: httpx.Response(200, content=chunks(b'{"ok": true}')))
    got = bounded(small, 64)
    check("a small body comes back whole", got.body == b'{"ok": true}' and not got.over_limit)
    check("the in-flight count returns to 0", small.in_flight == 0, str(small.in_flight))
    big = mock_client(lambda req: httpx.Response(200, content=chunks(b"x" * 5_000_000)))
    got = bounded(big, 65_536)
    check(
        "a 5 MB body is cut at the cap",
        got.over_limit and len(got.body) == 65_536,
        str(len(got.body)),
    )
    bomb = gzip.compress(b"\0" * 50_000_000)
    zipped = mock_client(
        lambda req: httpx.Response(200, content=chunks(bomb), headers={"content-encoding": "gzip"})
    )
    tracemalloc.start()
    got = bounded(zipped, 65_536)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    check(
        f"a {len(bomb) // 1024} KB gzip body that would expand to 50 MB comes back as sent",
        got.body == bomb and not got.over_limit,
    )
    check(f"and is never expanded ({peak / 1e6:.1f} MB peak, under 8)", peak < 8_000_000)
    check(
        "the cap must be positive",
        isinstance(
            raised(lambda: bounded(mock_client(lambda r: httpx.Response(200)), 0)), ValueError
        ),
    )
    for bad in (float("nan"), True, 1.5):
        empty = mock_client(lambda r: httpx.Response(200))
        check(
            f"a cap of {bad!r} is refused, not read as no cap",
            isinstance(raised(partial(bounded, empty, bad)), ValueError),
        )
    test_cap_edges()


def sized(size: int) -> Callable[[httpx.Request], httpx.Response]:
    """A mock handler that streams a body of `size` bytes."""
    return lambda request: httpx.Response(200, content=chunks(b"x" * size))


def test_cap_edges() -> None:
    """A body of exactly the cap is whole, one byte more is over, and every call is counted."""
    for size, over in ((65_536, False), (65_537, True)):
        client = mock_client(sized(size))
        got = bounded(client, 65_536)
        check(
            f"a {size}-byte body is {'over' if over else 'within'} a 65,536-byte cap",
            got.over_limit is over and len(got.body) == 65_536,
            str(len(got.body)),
        )
        check(
            "and the request is counted",
            client.total_requests == 1 and client.by_caller["check"]["requests"] == 1,
            f"{client.total_requests} {client.by_caller}",
        )
    one = mock_client(lambda req: httpx.Response(200, content=chunks(b"ab")))
    got = bounded(one, 1)
    check("a cap of 1 reads one byte", got.body == b"a" and got.over_limit)

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    slow = mock_client(timeout)
    check(
        "a read timeout is raised", isinstance(raised(lambda: bounded(slow, 64)), httpx.ReadTimeout)
    )
    check(
        "and counted, in total and for the check caller",
        slow.read_timeouts == 1
        and slow.by_caller["check"]["read_timeouts"] == 1
        and slow.in_flight == 0,
        f"{slow.read_timeouts} {slow.by_caller} {slow.in_flight}",
    )


class Bodies(http.server.BaseHTTPRequestHandler):
    """Serves /small (12 bytes) and /big (1 MB) over plain HTTP."""

    def do_GET(self) -> None:
        body = b'{"ok": true}' if self.path == "/small" else b"x" * 1_000_000
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client stopped reading at its cap, as it should

    @override
    def log_message(self, format: str, *args: Any) -> None:
        """Keep the test's output to its assertions."""


def test_real_transport() -> None:
    """get_bounded over httpx's own transport and a real socket, as production runs it."""
    print("\nget_bounded over a real socket:")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Bodies)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
    )
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    async def get(path: str) -> Any:
        client = HttpClient()
        try:
            return await asyncio.wait_for(client.get_bounded(base + path, 65_536), RUN_TIMEOUT_S)
        finally:
            await client.aclose()

    try:
        got = asyncio.run(get("/small"))
        check("a small body comes back whole", got.body == b'{"ok": true}' and not got.over_limit)
        got = asyncio.run(get("/big"))
        check(
            "a 1 MB body stops at the cap",
            got.over_limit and len(got.body) == 65_536,
            str(len(got.body)),
        )
    finally:
        with contextlib.ExitStack() as cleanup:
            cleanup.callback(thread.join, timeout=5.0)
            cleanup.callback(server.server_close)
            cleanup.callback(server.shutdown)


async def trickle() -> AsyncIterator[bytes]:
    """A body that sends one byte every 50 ms and never ends."""
    for _ in range(100_000):
        await asyncio.sleep(0.05)
        yield b" "


def test_trickle_deadline() -> None:
    """A body that never finishes ends at the status check's deadline."""
    print("\nthe deadline over a real streamed body:")
    client = mock_client(lambda req: httpx.Response(200, content=trickle()))
    names = vars(l0r)
    original = names["FETCH_DEADLINE_S"]
    names["FETCH_DEADLINE_S"] = 0.5

    async def go() -> Any:
        try:
            return await asyncio.wait_for(
                l0r.RadomeStatusCheck().run(cast("CheckContext", SimpleNamespace(http=client))),
                RUN_TIMEOUT_S,
            )
        finally:
            await client.aclose()

    started = time.monotonic()
    try:
        result = asyncio.run(go())
    finally:
        names["FETCH_DEADLINE_S"] = original
    took = time.monotonic() - started
    check(
        f"the check fails at the deadline ({took:.2f} s)",
        result.status == "fail" and took < 3.0 and "within 0.5 s" in result.summary,
        result.summary,
    )
    check("and leaves nothing in flight", client.in_flight == 0, str(client.in_flight))


def main() -> int:
    """Run every test and report."""
    for test in (
        test_certificate_expiry,
        test_get_bounded,
        test_real_transport,
        test_trickle_deadline,
    ):
        test()
    if failures:
        print(f"\n{len(failures)} FAILED: {', '.join(failures)}")
        return 1
    print("\nall radome I/O assertions passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
