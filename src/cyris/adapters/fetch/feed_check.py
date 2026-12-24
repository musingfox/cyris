"""The onboarding wizard's check of a feed the reader pastes: a feed, or a home page that links one.

One fetch of the address, through `GuardedHttp`, parsed with feedparser as
`RssSource` parses a feed. A page is not a feed, so a page that names one with
`<link rel="alternate">` is followed once to that feed and parsed in turn. The
feed passes when it has at least one entry, and is named by its own title.

The words matched are `feed_check.json`'s, and each refusal is a code the UI
catalogs word as `feed_check.<code>` (ADR-0027); the order of the fetches and
the attributes read are here.
"""

from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import logging
import re
import socket
import urllib.request
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import cache
from html.parser import HTMLParser
from importlib.resources import files
from typing import Literal
from urllib.parse import urljoin, urlsplit

import feedparser
import httpcore
import httpx

from cyris.adapters.http_client import USER_AGENT, HttpClient

logger = logging.getLogger(__name__)

# The most one answer may hold, counted as it streams in. A busy site's feed is
# a few hundred kilobytes; past this the answer is refused before it is parsed.
# grade A: the check fetches a reader-typed address, so the caps bound what one press can make it
# read and how long the reader waits.
MAX_BYTES = 5 * 1024 * 1024
# Redirects followed by hand, so each hop's host is checked before it is asked.
MAX_REDIRECTS = 5
TIMEOUT_SECONDS = 30
# Per address, so a silently dropped IPv6 connect leaves time to try IPv4.
CONNECT_TIMEOUT_SECONDS = 10
# One press, every fetch and redirect included: the reader is waiting on it.
CHECK_DEADLINE_SECONDS = 60

Resolver = Callable[[str], Awaitable[list[str]]]

# Every refusal the check makes. `url` is the address that failed, which after a home
# page is the feed it linked; the catalogs' `feed_check.` messages read the fields each
# refusal is raised with.
FeedRefusal = Literal[
    "not_a_url",
    "unreachable",
    "http_status",
    "not_a_feed",
    "no_feed_link",
    "no_articles",
    "already_listed",
    "not_public",
    "too_many_redirects",
    "too_large",
    "encoded",
]


@cache
def _vocabulary() -> dict:
    raw = (files(__package__) / "feed_check.json").read_text(encoding="utf-8")
    return {k: v for k, v in json.loads(raw).items() if not k.startswith("_")}


def _parse(content: bytes) -> feedparser.FeedParserDict:
    # Wrapped: feedparser opens bytes that name a file as that file.
    return feedparser.parse(io.BytesIO(content))


def _media_type(value: str | None) -> str:
    return (value or "").split(";", 1)[0].strip().lower()


class FeedCheckError(Exception):
    """A refusal by its code and the fields its message reads; `name` is set when the feed
    is already listed."""

    def __init__(self, code: FeedRefusal, **fields: str) -> None:
        super().__init__(code, fields)
        self.code = code
        self.fields = fields
        self.name = fields.get("name") if code == "already_listed" else None


@dataclass(frozen=True)
class CheckedFeed:
    """A feed that passed: its own title and the address it was finally read from."""

    name: str
    url: str


class _FeedLinks(HTMLParser):
    """Every `<link rel="alternate">` href whose type is a feed type, in page order."""

    def __init__(self, types: set[str]) -> None:
        super().__init__(convert_charrefs=True)
        self._types = types
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "link":
            return
        found = {key: value or "" for key, value in attrs}
        rel = found.get("rel", "").lower().split()
        href = found.get("href", "").strip()
        if "alternate" in rel and _media_type(found.get("type")) in self._types and href:
            self.hrefs.append(href)


def feed_link(page: str, base: str) -> str | None:
    """The first RSS or Atom feed a page links with `<link rel="alternate">`, made absolute."""
    parser = _FeedLinks({t.lower() for t in _vocabulary()["feed_link_types"]})
    parser.feed(page)
    parser.close()
    for href in parser.hrefs:
        try:
            return urljoin(base, href)
        except ValueError:
            continue
    return None


def _same_address(a: str, b: str) -> bool:
    """One address written two ways: a trailing slash or the host's case differs."""

    def key(url: str) -> tuple[str, str, str, str]:
        parts = urlsplit(url.strip())
        return (parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query)

    try:
        return key(a) == key(b)
    except ValueError:
        return False


def listed_as(urls: list[str], taken: Sequence[tuple[str, str]]) -> str | None:
    """The name a listed feed has when any of `urls` is its address, else None."""
    for name, url in taken:
        if url and any(_same_address(url, candidate) for candidate in urls):
            return name
    return None


def unique_name(title: str, url: str, taken: list[str]) -> str:
    """The feed's title, or failing that its host, made distinct from every taken name.

    A name is a source's key, so a second source under one name would replace
    the first. A clash takes the host after it, then a number.
    """
    host = urlsplit(url).hostname or url
    base = " ".join(title.split()) or host
    used = {name.casefold() for name in taken}
    if base.casefold() not in used:
        return base
    name = f"{base} ({host})" if base != host else base
    n = 2
    candidate = name
    while candidate.casefold() in used:
        candidate = f"{name} {n}"
        n += 1
    return candidate


async def resolve_host(host: str) -> list[str]:
    """Every address `host` resolves to."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    return [info[4][0] for info in infos]


# grade A: RFC 6052's well-known NAT64 prefix, whose last 32 bits are the IPv4 address it reaches.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
# grade A: the only IPv6 block IANA allocates as global unicast; Python's `is_global` also passes
# reserved space outside it, which a lenient proxy may read as another address.
_GLOBAL_UNICAST = ipaddress.ip_network("2000::/3")
# What a host name may hold once IDNA-encoded. Anything else, a percent escape above all, is
# a host a proxy may decode into one the check never judged.
_NAME = re.compile(r"[a-z0-9_.-]+")


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    # An IPv6 spelling of an IPv4 address is judged by the IPv4 address it carries.
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped.is_global
        if int(ip) >> 32 == 0 or ip in _NAT64:
            return _is_public(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
        if ip not in _GLOBAL_UNICAST:
            return False
    return ip.is_global and not ip.is_multicast


def _literal_address(host: str) -> str | None:
    """The address `host` writes out, in any spelling a resolver reads (`127.1`,
    `2130706433`, `0x7f.1`, octal), or None when it is a name."""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        return socket.inet_ntoa(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def _form_refusal(url: httpx.URL) -> FeedRefusal | None:
    """Why `url` is refused by how it is written alone, or None.

    A scheme other than http or https and an address carrying a user or password are not a
    feed's address; an address that is not public, a host of one label and the local names
    are not on the public web. The names are the hosted Worker's (`hosted_policy`); its
    refusal of every address written as numbers and of ports other than 80 and 443 is not
    taken (ADR-0117).
    """
    from cyris.adapters.hosted import hosted_policy

    if url.scheme not in ("http", "https") or url.userinfo:
        return "not_a_url"
    # What goes on the wire, to the proxy or the resolver: lower case, IDNA-encoded.
    host = url.raw_host.decode("ascii").lower().rstrip(".")
    if (address := _literal_address(host)) is not None:
        return None if _is_public(address) else "not_public"
    if not _NAME.fullmatch(host):
        return "not_a_url"
    rules = hosted_policy()["source_url"]
    if (
        "." not in host
        or host in rules["local_hosts"]
        or host.endswith(tuple(rules["local_suffixes"]))
    ):
        return "not_public"
    return None


async def _public_addresses(host: str, resolve: Resolver, url: str) -> list[str]:
    """What `host` resolves to, refused unless every address is on the public web."""
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            addresses = await resolve(host)
        except OSError as e:
            raise httpx.ConnectError(f"cannot resolve {host}") from e
    if not addresses or not all(_is_public(a) for a in addresses):
        raise FeedCheckError("not_public", url=url)
    return addresses


class _PublicOnlyBackend(httpcore.AsyncNetworkBackend):
    """Connects to an address it resolved and checked itself, never one resolved again later.

    A check made before the request is not enough: a name can answer it with a
    public address and the connect that follows with a private one. TLS still
    names the host, since httpcore passes it to `start_tls` apart from this.
    """

    def __init__(self, resolve: Resolver) -> None:
        self._resolve = resolve
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        addresses = await _public_addresses(host, self._resolve, f"{host}:{port}")
        # In resolver order, which often puts IPv6 first on a host that has no IPv6 route.
        for address in dict.fromkeys(addresses):
            try:
                return await self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                error = e
        raise error

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError("unix sockets are never asked")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _PublicOnlyTransport(httpx.AsyncHTTPTransport):
    # httpx 0.28 takes no network backend, so the pool it built is replaced by one that has it.
    def __init__(self, resolve: Resolver) -> None:
        super().__init__(trust_env=False)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            network_backend=_PublicOnlyBackend(resolve),
        )


def _without_trailing_dot(url: str) -> str:
    """`url` with its host's trailing dots dropped, so `NO_PROXY` matches the host it names
    however it is written."""
    target = httpx.URL(url)
    if not target.host.endswith("."):
        return url
    return str(target.copy_with(host=target.host.rstrip(".")))


def _proxy_mounts() -> dict[str, httpx.AsyncBaseTransport | None]:
    """A transport for each proxy the process's environment names, and None, the client's
    own transport, for each host `NO_PROXY` exempts.

    httpx's reading of the variables (`httpx._utils.get_environment_proxies`), but from
    `getproxies_environment`: `getproxies`, which httpx calls, falls back to the operating
    system's settings on macOS and Windows, and a proxy app the reader runs must not move the
    check off the strict transport unasked (ADR-0117).
    """
    found = urllib.request.getproxies_environment()
    proxies = {scheme: found[scheme] for scheme in ("http", "https", "all") if found.get(scheme)}
    if not proxies:
        return {}
    # The CA the environment names, as any httpx client trusts; through a proxy that
    # intercepts TLS, as the end-to-end suite's does, no other CA would do.
    verify = httpx.create_ssl_context(trust_env=True)
    mounts: dict[str, httpx.AsyncBaseTransport | None] = {}
    for scheme, proxy in proxies.items():
        proxy = proxy if "://" in proxy else f"http://{proxy}"
        mounts[f"{scheme}://"] = httpx.AsyncHTTPTransport(proxy=proxy, verify=verify)
    for host in (h.strip() for h in found.get("no", "").split(",")):
        if host == "*":
            return {}
        # `*.example.com`, which httpx would read as `**.example.com` and match nothing by.
        host = host.removeprefix("*")
        if not host:
            continue
        try:
            literal = ipaddress.ip_address(host.split("/", 1)[0])
        except ValueError:
            literal = None
        if "://" in host:
            mounts[host] = None
        elif isinstance(literal, ipaddress.IPv6Address):
            mounts[f"all://[{host}]"] = None
        elif literal is not None or host.lower() == "localhost":
            mounts[f"all://{host}"] = None
        else:
            mounts[f"all://*{host}"] = None
    return mounts


class GuardedHttp:
    """GETs that reach only the public web, for an address a reader typed.

    The check runs inside the deployment, so an address on a private, loopback
    or link-local network would read what only the deployment can see. Every
    hop is refused first by how its address is written (`_form_refusal`). Then it
    takes one of two paths. Where the process's environment names a proxy for
    it, the request goes to that proxy, which resolves the name. Everywhere else,
    the default, its host must resolve to public addresses alone, checked before
    the request for a refusal that names the address and again at the connect,
    which uses the address it checked (ADR-0117). Redirects are followed by hand
    so each one is judged again, and an answer is read only up to `MAX_BYTES`.
    """

    def __init__(self, resolve: Resolver = resolve_host) -> None:
        self._resolve = resolve
        self._strict = _PublicOnlyTransport(resolve)
        # Why every check fails, when the environment names proxy settings httpx cannot use.
        self._unusable_proxy: str | None = None
        try:
            self._client = self._new_client(_proxy_mounts())
        # A SOCKS proxy without socksio, an unknown scheme, a NO_PROXY entry httpx cannot
        # read, a CA file that is missing. The server built this at start and must still
        # start; the check fails rather than go around the proxy the environment names.
        except (ImportError, ValueError, OSError, httpx.InvalidURL) as e:
            self._client = self._new_client({})
            self._unusable_proxy = "the proxy settings this server runs with cannot be used"
            # The exception's own text can quote a proxy URL and its password.
            detail = str(e) if isinstance(e, ImportError) else type(e).__name__
            logger.warning(
                "Feed check: the proxy settings in the environment (HTTP_PROXY, HTTPS_PROXY, "
                "ALL_PROXY, NO_PROXY, SSL_CERT_FILE, SSL_CERT_DIR) cannot be used (%s); "
                "every feed check fails until they are fixed",
                detail,
            )

    def _new_client(self, mounts: dict[str, httpx.AsyncBaseTransport | None]) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._strict,
            # Mounted by hand: httpx reads no proxy from the environment for a client given
            # its own transport, and would read the operating system's settings if it did.
            mounts=mounts,
            trust_env=False,
            timeout=httpx.Timeout(TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
            follow_redirects=False,
            # Uncompressed, so `MAX_BYTES` counts what arrives, not what one chunk inflates to.
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
        )

    async def get(self, url: str) -> httpx.Response:
        if self._unusable_proxy is not None:
            raise FeedCheckError("unreachable", url=url, reason=self._unusable_proxy)
        for _ in range(MAX_REDIRECTS + 1):
            url = _without_trailing_dot(url)
            await self._admit(url)
            response = await self._client.send(self._client.build_request("GET", url), stream=True)
            try:
                if response.is_redirect and "location" in response.headers:
                    url = urljoin(str(response.url), response.headers["location"])
                    continue
                # Asked for identity; an answer encoded anyway could inflate past any cap.
                encoding = response.headers.get("content-encoding", "").strip().lower()
                if encoding not in ("", "identity"):
                    raise FeedCheckError("encoded", url=url)
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise FeedCheckError("too_large", url=url)
            finally:
                await response.aclose()
            # Read whole already, so the copy drops the headers that describe the wire form.
            headers = [
                (k, v)
                for k, v in response.headers.multi_items()
                if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
            ]
            return httpx.Response(
                response.status_code, headers=headers, content=bytes(body), request=response.request
            )
        raise FeedCheckError("too_many_redirects", url=url)

    async def _admit(self, url: str) -> None:
        target = httpx.URL(url)
        if (refusal := _form_refusal(target)) is not None:
            raise FeedCheckError(refusal, url=url)
        # The client's own choice of transport, so the path judged is the path taken.
        if self._client._transport_for_url(target) is self._strict:
            await _public_addresses(target.raw_host.decode("ascii"), self._resolve, url)

    async def close(self) -> None:
        await self._client.aclose()


class FeedChecker:
    """Fetches and parses one pasted address, following a home page to its feed once."""

    def __init__(self, http_client: HttpClient | GuardedHttp | None = None) -> None:
        self._http = http_client or GuardedHttp()

    async def check(self, url: str, taken: Sequence[tuple[str, str]] = ()) -> CheckedFeed:
        """The feed at `url`, named apart from every `(name, url)` in `taken`.

        Refused, with the listed name on the error, when the address pasted,
        the feed a page linked or the address a redirect ended on is already one
        of `taken`: a second source for one feed would only fetch it twice.
        """
        pasted = url.strip()
        if (name := listed_as([pasted], taken)) is not None:
            raise FeedCheckError("already_listed", name=name)
        try:
            async with asyncio.timeout(CHECK_DEADLINE_SECONDS):
                title, final, linked = await self._read(pasted)
        except TimeoutError as e:
            reason = f"no answer within {CHECK_DEADLINE_SECONDS} seconds"
            raise FeedCheckError("unreachable", url=pasted, reason=reason) from e
        if (name := listed_as([a for a in (linked, final) if a], taken)) is not None:
            raise FeedCheckError("already_listed", name=name)
        return CheckedFeed(name=unique_name(title, final, [n for n, _ in taken]), url=final)

    async def _read(self, url: str) -> tuple[str, str, str | None]:
        """The feed's own title, the address it was read from and the link a page gave, if any."""
        try:
            parts = urlsplit(url)
            web = parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
        except ValueError:
            web = False
        if not web:
            raise FeedCheckError("not_a_url")

        linked = None
        response = await self._get(url)
        parsed = await asyncio.to_thread(_parse, response.content)
        if not parsed.version:
            if _media_type(response.headers.get("content-type")) not in _vocabulary()["html_types"]:
                raise FeedCheckError("not_a_feed", url=url)
            # Off the event loop, as the feed parse is: the page may be MAX_BYTES of tags.
            page = response
            linked = await asyncio.to_thread(lambda: feed_link(page.text, str(page.url)))
            if linked is None:
                raise FeedCheckError("no_feed_link", url=url)
            url = linked
            response = await self._get(url)
            parsed = await asyncio.to_thread(_parse, response.content)
            if not parsed.version:
                raise FeedCheckError("not_a_feed", url=url)

        if not parsed.entries:
            raise FeedCheckError("no_articles", url=url)
        # The address the feed was read from, after any redirect, is the one a run polls.
        return str(parsed.feed.get("title", "")), str(response.url), linked

    async def _get(self, url: str) -> httpx.Response:
        """One GET, no retry: the reader is waiting and can press again.

        An error answer is named by its status only: its body is what a server
        said to the deployment, not something to read back to the page.
        """
        try:
            response = await self._http.get(url)
        # A malformed address or redirect target is not an HTTPError, but is as unreachable;
        # ValueError covers urllib's (an unclosed `[`) and the IDNA codec's UnicodeError.
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
            reason = str(e) or type(e).__name__
            raise FeedCheckError("unreachable", url=url, reason=reason) from e
        if not response.is_success:
            logger.info("Feed check: %s answered HTTP %d", url, response.status_code)
            raise FeedCheckError("http_status", url=url, status=str(response.status_code))
        return response

    async def close(self) -> None:
        await self._http.close()
