"""Polite HTTP client used by every collector.

Rules (see the README):
- one request at a time, with a pause between requests to the same host that
  is the larger of the configured delay and the site's robots.txt Crawl-delay
  (a site asking for more than 60 seconds is skipped, not waited for);
- robots.txt is respected as RFC 9309 defines it (wildcards, longest match,
  redirects followed up to 5; see robots.py); when it cannot be read (server
  error, network error) the site is skipped rather than assumed open; 401
  means "disallow all" and 403/429 count as a block, as anywhere;
- an honest User-Agent naming the project, never a browser imitation;
- a cap on requests per host per run;
- a page whose connection drops or times out is asked for once more, after the
  same pause and counting in the cap; an answer, whatever it is, never is;
- the first block (HTTP 403 or 429, or a CAPTCHA/verification page with any
  status) stops the host for the rest of the run; nothing tries to work around
  it. A host is its name: "site.test" and "site.test:443" share one state;
- successful responses are cached on disk and reused while fresh; reading the
  cache sends no request.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit

from househunter import __version__
from househunter.config import MIN_DELAY_SECONDS
from househunter.robots import RobotsRules, decode_robots

if TYPE_CHECKING:
    from househunter.config import Config

PROJECT_URL = "https://github.com/AtilaU19/house-hunter"
ROBOTS_TOKEN = "HouseHunter"
log = logging.getLogger(__name__)
# Set by the browser page (househunter.app): one "~ host count" line per request, so
# that a collection of an hour shows it is moving.
PROGRESS_ENV = "HOUSE_HUNTER_PROGRESS"

DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_BYTES = 10 * 1024 * 1024
BLOCK_STATUSES = frozenset({403, 429})
# A site asking for a longer pause than this is skipped instead of waited for.
MAX_CRAWL_DELAY_SECONDS = 60.0
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Pages that are a verification wall rather than content. Kept specific on
# purpose: many listing pages embed a reCAPTCHA in their contact form, and that
# alone is not a block.
_BLOCK_PAGE_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"<title>\s*just a moment\.\.\.\s*</title>",
        r"<title>[^<]*attention required[^<]*cloudflare[^<]*</title>",
        r"<title>[^<]*(captcha|access denied|are you a robot|verify you are human)[^<]*</title>",
        r"/cdn-cgi/challenge-platform/",
        r"\bcf-chl-",
        r"captcha-delivery\.com",
        r"px-captcha",
        r"verify (that )?you are (a )?human",
    )
]


class FetchError(Exception):
    """A request could not be completed."""


class Unanswered(FetchError):
    """The connection failed, dropped or timed out before a whole answer."""


class Blocked(FetchError):
    """The site refused us; stop collecting from it in this run."""


class Disallowed(FetchError):
    """robots.txt does not allow this URL (or could not be read).

    ``site_wide`` is True when nothing on the site may be fetched (robots.txt
    unreadable, or a Crawl-delay above the limit); False when only this URL is
    disallowed."""

    def __init__(self, message: str, *, site_wide: bool = False) -> None:
        super().__init__(message)
        self.site_wide = site_wide


class Interrupted(FetchError):
    """A download stopped midway; what arrived is kept in the partial file.

    ``total`` is the size the server announced (None when it did not) and
    ``validator`` the ETag or date that identifies this version of the file."""

    def __init__(self, message: str, *, total: int | None, validator: str | None) -> None:
        super().__init__(message)
        self.total = total
        self.validator = validator


class BudgetExhausted(FetchError):
    """The per-run request cap for this host was reached."""


@dataclass(frozen=True)
class RawResponse:
    status: int
    url: str
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class Response:
    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    body: bytes
    fetched_at: str
    from_cache: bool = False

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def text(self) -> str:
        match = re.search(r"charset=([\w.-]+)", self.headers.get("content-type", ""), re.I)
        encoding = match.group(1) if match else "utf-8"
        try:
            return self.body.decode(encoding, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


Transport = Callable[[str, dict[str, str], float, int], RawResponse]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def urllib_transport(
    url: str, headers: dict[str, str], timeout: float, max_bytes: int
) -> RawResponse:
    """Plain urllib transport. Redirects are returned, not followed, so the
    client can check robots.txt and blocks for the target host first."""
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        try:
            response = _OPENER.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            status = response.status if hasattr(response, "status") else response.code
            hdrs = {k.lower(): v for k, v in response.headers.items()}
            try:
                body = response.read(max_bytes + 1)
            except (OSError, http.client.HTTPException):
                if status == 200:
                    raise
                body = b""  # the status is the answer: a refusal is never asked again
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # URLError and timeouts are OSError; a truncated body or a malformed
        # status line is HTTPException.
        kind = FetchError if isinstance(exc, ValueError) else Unanswered
        raise kind(f"{url}: {getattr(exc, 'reason', None) or exc!r}") from exc
    if len(body) > max_bytes:
        raise FetchError(f"{url}: response larger than {max_bytes} bytes")
    return RawResponse(status, url, hdrs, body)


# (url, headers, timeout, destination, max_bytes) -> response without body;
# a 200 body is written to the destination file, a 206 body added to its end.
Downloader = Callable[[str, dict[str, str], float, Path, int], RawResponse]
DEFAULT_MAX_DOWNLOAD_BYTES = 2 * 1024**3
_CONTENT_RANGE = re.compile(r"bytes (\d+)-\d+/(\d+)")


def _validator(headers: dict[str, str]) -> str | None:
    """What If-Range accepts: a strong ETag, else the modification date."""
    etag = headers.get("etag", "")
    if etag.startswith('"'):
        return etag
    return headers.get("last-modified") or None


def urllib_downloader(
    url: str, headers: dict[str, str], timeout: float, dest: Path, max_bytes: int
) -> RawResponse:
    """Stream a response body to a file (only for status 200, or 206 when the
    headers ask for the rest of a partial file)."""
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        try:
            response = _OPENER.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            status = response.status if hasattr(response, "status") else response.code
            hdrs = {k.lower(): v for k, v in response.headers.items()}
            if status not in (200, 206):
                return RawResponse(status, url, hdrs, response.read(200_000))
            written = 0
            length = hdrs.get("content-length", "")
            total = int(length) if length.isdigit() else None
            if status == 206:
                written = dest.stat().st_size if dest.exists() else 0
                match = _CONTENT_RANGE.fullmatch(hdrs.get("content-range", "").strip())
                if not match or int(match.group(1)) != written:
                    raise FetchError(f"{url}: the server sent another part of the file")
                total = int(match.group(2))
                asked, sent = headers.get("If-Range"), _validator(hdrs)
                if asked and sent and asked != sent:
                    raise FetchError(f"{url}: the file changed during the download")
            with open(dest, "ab" if status == 206 else "wb") as out:
                while True:
                    try:
                        # read1 returns what has arrived: nothing is lost
                        # when the connection drops before a full block.
                        chunk = response.read1(1024 * 1024)
                    except (OSError, http.client.HTTPException) as exc:
                        raise Interrupted(
                            f"{url}: {exc!r} after {written} of {total or 'unknown'} bytes",
                            total=total,
                            validator=_validator(hdrs),
                        ) from exc
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        raise FetchError(f"{url}: larger than {max_bytes} bytes")
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if total is not None and written < total:
                raise Interrupted(
                    f"{url}: incomplete download ({written} of {total} bytes)",
                    total=total,
                    validator=_validator(hdrs),
                )
            if total is not None and written > total:
                raise FetchError(f"{url}: {written} bytes received, {total} announced")
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise FetchError(f"{url}: {getattr(exc, 'reason', None) or exc!r}") from exc
    return RawResponse(status, url, hdrs, b"")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def looks_blocked(body: bytes) -> str | None:
    """The verification-wall marker found in a page, if any."""
    head = body[:200_000].decode("utf-8", errors="replace")
    for pattern in _BLOCK_PAGE_PATTERNS:
        if pattern.search(head):
            return pattern.pattern
    return None


@dataclass
class _HostState:
    last_request: float | None = None
    requests: int = 0
    blocked: str | None = None
    robots: RobotsRules | None = None
    robots_error: str | None = None
    crawl_delay: float = 0.0


@dataclass
class PoliteClient:
    delay_seconds: float
    max_requests_per_host: int
    cache_dir: Path | None = None
    cache_max_age: timedelta = timedelta(hours=24)
    contact: str = ""
    transport: Transport = urllib_transport
    downloader: Downloader = urllib_downloader
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = utc_now
    timeout: float = DEFAULT_TIMEOUT
    max_bytes: int = DEFAULT_MAX_BYTES
    max_redirects: int = 5
    max_resumes: int = 40  # of one download
    max_crawl_delay: float = MAX_CRAWL_DELAY_SECONDS
    on_request: Callable[[str, int], None] | None = None  # host, requests so far
    _hosts: dict[str, _HostState] = field(default_factory=dict, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.delay_seconds >= MIN_DELAY_SECONDS:  # also rejects NaN
            raise ValueError(f"delay_seconds must be at least {MIN_DELAY_SECONDS}")
        if self.max_requests_per_host < 1:
            raise ValueError("max_requests_per_host must be at least 1")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in self.contact):
            raise ValueError("contact must be a single line of text")

    @property
    def user_agent(self) -> str:
        extra = f"; {self.contact}" if self.contact else ""
        return f"{ROBOTS_TOKEN}/{__version__} (+{PROJECT_URL}{extra})"

    # -- public API ---------------------------------------------------------

    def get(
        self,
        url: str,
        *,
        max_age: timedelta | None = None,
        cache: bool = True,
        follow_redirects: bool = True,
    ) -> Response:
        """Fetch a URL politely. Raises Blocked, Disallowed, BudgetExhausted or
        FetchError; any other HTTP status (404, 410, 500...) is returned.

        ``cache=False`` neither reads nor writes the cache: for pages whose
        content changes between runs (search results) or that should not be
        kept on disk. ``follow_redirects=False`` returns a redirect as it is
        (status 3xx, ``headers["location"]``), so the caller can recognize a
        "listing not found" redirect without fetching its target."""
        with self._lock:
            age = self.cache_max_age if max_age is None else max_age
            return self._get(
                url, age if cache else timedelta(0), store=cache, follow=follow_redirects
            )

    def download(
        self, url: str, dest: Path, *, max_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES
    ) -> Path:
        """Download a (large) public file to ``dest`` with the same rules as
        get(): robots.txt, pause, block detection, request cap, redirects
        checked hop by hop. A connection that drops is resumed where it
        stopped, as a new paced request, while each attempt brings something;
        when the server names no version (ETag or date), only the size tells
        whether the file is still the same.
        The file appears only when complete."""
        dest = Path(dest)
        part = dest.with_name(dest.name + ".part")
        with self._lock:
            target = url
            redirects = resumes = 0
            extra: dict[str, str] = {}
            total: int | None = None
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                part.unlink(missing_ok=True)
                while True:
                    had = part.stat().st_size if part.exists() else 0
                    try:
                        raw = self._fetch(
                            target, check_robots=True, sink=part, sink_max=max_bytes, extra=extra
                        )
                    except Interrupted as exc:
                        size = part.stat().st_size if part.exists() else 0
                        if exc.total is None or size <= had or resumes >= self.max_resumes:
                            raise
                        if total is not None and exc.total != total:
                            raise FetchError(
                                f"{url}: the file changed during the download"
                            ) from exc
                        total = exc.total
                        resumes += 1
                        extra = {"Range": f"bytes={size}-"}
                        if exc.validator:
                            extra["If-Range"] = exc.validator
                        log.info("resuming %s at %d of %d bytes", url, size, total)
                        continue
                    location = raw.headers.get("location")
                    if raw.status in REDIRECT_STATUSES and location:
                        if extra:  # the rest would come from another address
                            raise FetchError(f"{url}: the file moved during the download")
                        redirects += 1
                        if redirects > self.max_redirects:
                            raise FetchError(f"{url}: more than {self.max_redirects} redirects")
                        target = urljoin(target, location)
                        continue
                    break
                if raw.status not in (200, 206):
                    raise FetchError(f"{url}: HTTP {raw.status}")
                if total is not None and part.stat().st_size != total:
                    raise FetchError(f"{url}: the file changed during the download")
                os.replace(part, dest)
            except OSError as exc:  # disk full, no permission, a file in the way
                raise FetchError(f"cannot write {dest}: {exc}") from exc
            finally:
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass
        return dest

    def mark_blocked(self, url_or_host: str, reason: str) -> None:
        """Let a collector report a block it detected itself (e.g. a login wall)."""
        parts = urlsplit(url_or_host)
        host = parts.hostname if parts.netloc else url_or_host.lower()
        self._host(host or url_or_host.lower()).blocked = reason

    def blocked_hosts(self) -> dict[str, str]:
        return {h: s.blocked for h, s in self._hosts.items() if s.blocked}

    def requests_made(self, host: str) -> int:
        return self._host(host.lower()).requests

    # -- internals ----------------------------------------------------------

    def _host(self, host: str) -> _HostState:
        return self._hosts.setdefault(host, _HostState())

    @staticmethod
    def _split(url: str) -> tuple[str, str]:
        """(origin for robots.txt, host key). The key is the host name alone,
        so the same server reached with an explicit port or credentials in the
        URL shares one pause, one cap and one block."""
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            parts = urlsplit("")
            port = None
            bad_port = True
        else:
            bad_port = False
        if parts.scheme not in ("http", "https") or not parts.hostname or bad_port:
            raise FetchError(f"only http(s) URLs can be fetched, got {url!r}")
        host = parts.hostname
        shown = f"[{host}]" if ":" in host else host
        origin = f"{parts.scheme}://{shown}" + (f":{port}" if port else "")
        return origin, host

    def _get(
        self, url: str, max_age: timedelta, *, store: bool = True, follow: bool = True
    ) -> Response:
        cached = self._cache_read(url, max_age)
        if cached is not None:
            return cached
        target = url
        for _ in range(self.max_redirects + 1):
            try:
                raw = self._fetch(target, check_robots=True)
            except Unanswered as exc:
                log.info("no answer, asking once more: %s", exc)
                raw = self._fetch(target, check_robots=True)
            location = raw.headers.get("location")
            if follow and raw.status in REDIRECT_STATUSES and location:
                target = urljoin(target, location)
                continue
            break
        else:
            raise FetchError(f"{url}: more than {self.max_redirects} redirects")
        response = Response(
            url=url,
            final_url=target,
            status=raw.status,
            headers=raw.headers,
            body=raw.body,
            fetched_at=self.now().astimezone(timezone.utc).isoformat(timespec="seconds"),
        )
        if store and response.status == 200 and self.cache_max_age > timedelta(0):
            try:
                self._cache_write(url, response)
            except OSError as exc:
                # The page was fetched; losing its cache copy must not lose it.
                log.warning("could not cache %s: %s", url, exc)
        return response

    def _fetch(
        self,
        url: str,
        *,
        check_robots: bool,
        sink: Path | None = None,
        sink_max: int = DEFAULT_MAX_DOWNLOAD_BYTES,
        extra: dict[str, str] | None = None,
    ) -> RawResponse:
        origin, host = self._split(url)
        state = self._host(host)
        if state.blocked:
            raise Blocked(f"{host} is blocked for this run: {state.blocked}")
        if check_robots:
            self._check_robots(origin, host, url, state)
        if state.requests >= self.max_requests_per_host:
            raise BudgetExhausted(f"{host}: request cap of {self.max_requests_per_host} reached")
        self._wait(state)
        state.requests += 1
        if self.on_request is not None:
            self.on_request(host, state.requests)
        headers = {"User-Agent": self.user_agent, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.5"}
        headers.update(extra or {})
        try:
            if sink is None:
                raw = self.transport(url, headers, self.timeout, self.max_bytes)
            else:
                raw = self.downloader(url, headers, self.timeout, sink, sink_max)
        finally:
            state.last_request = self.clock()
        if raw.status in BLOCK_STATUSES:
            state.blocked = f"HTTP {raw.status} on {url}"
            raise Blocked(f"{host} answered HTTP {raw.status}; stopping this site for the run")
        if raw.status not in REDIRECT_STATUSES:
            body = raw.body
            if sink is not None and raw.status in (200, 206) and sink.exists():
                # Whatever type the server declares: a challenge page saved as
                # the file is still a block (binary files never match).
                with open(sink, "rb") as head:
                    body = head.read(200_000)
            marker = looks_blocked(body)
            if marker:
                state.blocked = f"verification page on {url}"
                raise Blocked(
                    f"{host} returned a verification page; stopping this site for the run"
                )
        return raw

    def _wait(self, state: _HostState) -> None:
        if state.last_request is None:
            return
        pause = max(self.delay_seconds, state.crawl_delay)
        remaining = state.last_request + pause - self.clock()
        if remaining > 0:
            self.sleep(remaining)

    def _check_robots(self, origin: str, host: str, url: str, state: _HostState) -> None:
        if state.robots is None and state.robots_error is None:
            self._load_robots(origin, state)
        if state.robots_error is not None:
            raise Disallowed(f"{host}: {state.robots_error}; skipping the site", site_wide=True)
        assert state.robots is not None
        if not state.robots.can_fetch(url):
            raise Disallowed(f"robots.txt of {host} does not allow {url}")

    def _load_robots(self, origin: str, state: _HostState) -> None:
        robots_url = f"{origin}/robots.txt"
        target = robots_url
        try:
            # Redirects are followed (RFC 9309 asks for at least five); each
            # hop is paced, capped and block-checked as its own host.
            for _ in range(self.max_redirects + 1):
                raw = self._fetch(target, check_robots=False)
                location = raw.headers.get("location")
                if raw.status in REDIRECT_STATUSES and location:
                    target = urljoin(target, location)
                    self._split(target)  # only http(s) targets
                    continue
                break
            else:
                state.robots_error = f"robots.txt redirected more than {self.max_redirects} times"
                return
        except (Blocked, BudgetExhausted):
            raise
        except FetchError as exc:
            state.robots_error = f"robots.txt could not be read ({exc})"
            return
        # 403 and 429 never get here: like on any page, they block the host.
        if raw.status == 401:
            rules = RobotsRules.disallow_all()
        elif 400 <= raw.status < 500:
            rules = RobotsRules.allow_all()
        elif raw.status != 200:
            state.robots_error = f"robots.txt answered HTTP {raw.status}"
            return
        else:
            rules = RobotsRules.parse(decode_robots(raw.body), ROBOTS_TOKEN)
        if rules.crawl_delay > self.max_crawl_delay:
            state.robots_error = (
                f"robots.txt asks for a Crawl-delay of {rules.crawl_delay:g} s, above the "
                f"{self.max_crawl_delay:g} s this client waits"
            )
            return
        state.crawl_delay = rules.crawl_delay
        state.robots = rules

    # -- cache --------------------------------------------------------------

    def _cache_paths(self, url: str) -> tuple[Path, Path] | None:
        if self.cache_dir is None:
            return None
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        folder = self.cache_dir / digest[:2]
        return folder / f"{digest}.json", folder / f"{digest}.body"

    def _cache_read(self, url: str, max_age: timedelta) -> Response | None:
        paths = self._cache_paths(url)
        if paths is None or max_age <= timedelta(0):
            return None
        meta_path, body_path = paths
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            body = body_path.read_bytes()
            fetched = datetime.fromisoformat(meta["fetched_at"])
            if meta.get("url") != url or self.now() - fetched > max_age:
                return None
            return Response(
                url=url,
                final_url=str(meta.get("final_url", url)),
                status=int(meta["status"]),
                headers={str(k): str(v) for k, v in dict(meta.get("headers", {})).items()},
                body=body,
                fetched_at=str(meta["fetched_at"]),
                from_cache=True,
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # A damaged or hand-edited cache entry is a cache miss.
            return None

    def _cache_write(self, url: str, response: Response) -> None:
        paths = self._cache_paths(url)
        if paths is None:
            return
        meta_path, body_path = paths
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta = {
            "url": url,
            "final_url": response.final_url,
            "status": response.status,
            "headers": response.headers,
            "fetched_at": response.fetched_at,
        }
        for path, data in ((body_path, response.body), (meta_path, json.dumps(meta).encode())):
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)


def _print_request(host: str, count: int) -> None:
    print(f"~ {host} {count}", flush=True)


def client_from_config(cfg: Config, **overrides) -> PoliteClient:  # noqa: ANN003
    """A client using the configuration's politeness settings and cache folder."""
    options = dict(
        delay_seconds=cfg.http.delay_seconds,
        max_requests_per_host=cfg.http.max_requests_per_site,
        cache_dir=cfg.data_dir / "cache" / "http",
        cache_max_age=timedelta(hours=cfg.http.cache_hours),
        contact=cfg.http.contact,
        on_request=_print_request if os.environ.get(PROGRESS_ENV) else None,
    )
    options.update(overrides)
    return PoliteClient(**options)
