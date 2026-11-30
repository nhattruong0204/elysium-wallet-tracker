"""Fetch a public HTTPS page without letting a URL reach our own network (SSRF guard).

The URLs come from token metadata, i.e. from whoever launched the token, and the fetch runs
inside the tracker's container next to PostgreSQL. So a fetch:

- accepts only ``https://`` on port 443, with no ``user:password@`` part;
- resolves the host once and refuses it unless EVERY address it resolves to is public: no
  private, loopback, link-local (cloud metadata at 169.254.169.254), CGNAT, multicast or
  reserved range, and no Docker service name (those resolve to private addresses);
- connects to the address it checked, with the original host name for SNI and the
  certificate check, so DNS rebinding cannot swap in another address after the check;
- applies all of that again to every redirect and follows at most ``max_redirects``;
- reads at most ``max_bytes``, one socket read at a time, and gives up at ``deadline_s``.

``safe_get`` raises ``Blocked`` for a URL it refuses and returns None for network trouble;
nothing else escapes. Plain ``http.client`` on purpose: ``requests`` resolves and connects
by itself and would follow redirects to hosts nobody checked.
"""

from __future__ import annotations

import functools
import http.client
import ipaddress
import logging
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urljoin, urlsplit

log = logging.getLogger(__name__)

UA = ("Mozilla/5.0 (compatible; elysium-wallet-tracker/1.0; "
      "+https://github.com/nhattruong0204/elysium-wallet-tracker)")
REDIRECTS = frozenset({301, 302, 303, 307, 308})


class Blocked(Exception):
    """The URL, or a redirect it led to, points somewhere this module does not fetch."""


@dataclass(frozen=True)
class Page:
    url: str                      # after redirects
    status: int
    content_type: str
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)   # lower-case names
    truncated: bool = False

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class _Conn(Protocol):
    def request(self, method: str, url: str, body: Any = ..., headers: Any = ...) -> None: ...
    def getresponse(self) -> Any: ...
    def close(self) -> None: ...


Resolver = Callable[..., list]
Opener = Callable[[str, str, float, ssl.SSLContext], _Conn]


def check_url(url: str) -> tuple[str, str]:
    """(host, path?query) of an https URL this module may fetch; Blocked otherwise."""
    try:
        u = urlsplit(str(url).strip())
        port = u.port
    except ValueError:
        raise Blocked("malformed URL") from None
    if u.scheme.lower() != "https" or not u.hostname:
        raise Blocked("only https:// URLs are fetched")
    if port not in (None, 443):
        raise Blocked("only port 443 is fetched")
    if u.username is not None or u.password is not None:
        raise Blocked("credentials in the URL")
    try:
        host = u.hostname.encode("idna").decode("ascii")
    except UnicodeError:
        raise Blocked("bad host name") from None
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    return host, path


def is_public(ip: str) -> bool:
    """True for an address on the public internet (IPv4-mapped IPv6 judged by its IPv4)."""
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        a = a.ipv4_mapped
    return a.is_global and not a.is_multicast


def public_address(host: str, resolver: Resolver = socket.getaddrinfo) -> str:
    """The address to connect to for `host`, provided every address it resolves to is
    public (one private record is enough to refuse: the resolver picks, not us)."""
    try:
        infos = resolver(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise Blocked(f"cannot resolve the host ({type(e).__name__})") from None
    ips = [str(i[4][0]) for i in infos]
    if not ips:
        raise Blocked("the host has no address")
    if not all(is_public(ip) for ip in ips):
        raise Blocked("the host resolves to a non-public address")
    v4 = [ip for ip in ips if ":" not in ip]
    return (v4 or ips)[0]     # IPv4 first: containers often have no IPv6 route


@functools.lru_cache(maxsize=1)
def _tls() -> ssl.SSLContext:
    try:
        import certifi  # shipped with requests; the slim image's system store may be thin
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:   # pragma: no cover - requests always brings certifi
        return ssl.create_default_context()


class _PinnedHTTPS(http.client.HTTPSConnection):
    """HTTPS to `host` over a TCP connection to an address checked beforehand."""

    def __init__(self, host: str, address: str, timeout: float, context: ssl.SSLContext):
        super().__init__(host, 443, timeout=timeout, context=context)
        self._address, self._tls_context = address, context

    def connect(self) -> None:
        sock = socket.create_connection((self._address, 443), self.timeout)
        try:
            self.sock = self._tls_context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _open(host: str, address: str, timeout: float, context: ssl.SSLContext) -> _Conn:
    return _PinnedHTTPS(host, address, timeout, context)


def _read(resp: Any, max_bytes: int, end: float, clock: Callable[[], float]
          ) -> tuple[bytes, bool]:
    """Up to max_bytes of the body, one socket read per call (read1), never past `end`."""
    buf = bytearray()
    while len(buf) <= max_bytes:
        if clock() > end:
            return bytes(buf[:max_bytes]), True
        chunk = resp.read1(min(65536, max_bytes + 1 - len(buf)))
        if not chunk:
            return bytes(buf), False
        buf += chunk
    return bytes(buf[:max_bytes]), True


def safe_get(url: str, *, timeout_s: float = 4.0, deadline_s: float = 8.0,
             max_bytes: int = 600_000, max_redirects: int = 3,
             accept: str = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
             headers: dict[str, str] | None = None,
             resolver: Resolver = socket.getaddrinfo, opener: Opener | None = None,
             clock: Callable[[], float] = time.monotonic) -> Page | None:
    """GET `url` under the rules in the module docstring. Blocked for a refused URL (or
    redirect); None when the network or the server fails."""
    end = clock() + deadline_s
    for _ in range(max_redirects + 1):
        host, path = check_url(url)
        address = public_address(host, resolver)
        if clock() > end:
            return None
        conn = (opener or _open)(host, address, timeout_s, _tls())
        try:
            conn.request("GET", path, headers={
                "Host": host, "User-Agent": UA, "Accept": accept,
                "Accept-Encoding": "identity", "Connection": "close", **(headers or {})})
            resp = conn.getresponse()
            if resp.status in REDIRECTS:
                where = resp.getheader("location")
                if not where:
                    return Page(url, resp.status, "", b"")
                url = urljoin(url, where.strip())
                continue
            body, truncated = _read(resp, max_bytes, end, clock)
            hdrs = {str(k).lower(): str(v) for k, v in (resp.getheaders() or [])}
            return Page(url, int(resp.status), resp.getheader("content-type") or "", body,
                        hdrs, truncated)
        except (OSError, http.client.HTTPException, ValueError) as e:
            log.debug("safe_get %s failed: %s", host, type(e).__name__)
            return None
        finally:
            conn.close()
    raise Blocked("too many redirects")
