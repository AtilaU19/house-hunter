from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from househunter.http import (
    Blocked,
    BudgetExhausted,
    Disallowed,
    FetchError,
    PoliteClient,
    RawResponse,
    looks_blocked,
)

ROBOTS_OK = b"User-agent: *\nDisallow: /private/\n"


class FakeWeb:
    """Transport, clock and sleep that never touch the network or wait."""

    def __init__(self, pages: dict[str, object]):
        self.pages = pages  # url -> RawResponse | bytes | Exception
        self.calls: list[tuple[str, dict[str, str], float]] = []
        self.t = 1000.0
        self.slept: list[float] = []
        self.wall = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def transport(self, url, headers, timeout, max_bytes):
        self.calls.append((url, headers, self.t))
        self.t += 0.1  # each request takes a little time
        page = self.pages.get(url, RawResponse(404, url, {}, b""))
        if isinstance(page, Exception):
            raise page
        if isinstance(page, bytes):
            return RawResponse(200, url, {"content-type": "text/html; charset=utf-8"}, page)
        return page

    def clock(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(round(seconds, 6))
        self.t += seconds

    def now(self):
        return self.wall

    def urls(self):
        return [c[0] for c in self.calls]


def client(web: FakeWeb, **kw) -> PoliteClient:
    options = dict(
        delay_seconds=5,
        max_requests_per_host=50,
        transport=web.transport,
        clock=web.clock,
        sleep=web.sleep,
        now=web.now,
    )
    options.update(kw)
    return PoliteClient(**options)


def test_pause_between_requests_and_honest_user_agent():
    web = FakeWeb(
        {"https://a.org/robots.txt": ROBOTS_OK, "https://a.org/1": b"x", "https://a.org/2": b"y"}
    )
    c = client(web, contact="me@example.org")
    assert c.get("https://a.org/1").text() == "x"
    assert c.get("https://a.org/2").text() == "y"
    assert web.urls() == ["https://a.org/robots.txt", "https://a.org/1", "https://a.org/2"]
    # every request after the first waits until 5 s have passed since the last one ended
    starts = [t for _, _, t in web.calls]
    assert all(b - a >= 5 for a, b in zip(starts, starts[1:], strict=False))
    ua = web.calls[1][1]["User-Agent"]
    assert ua.startswith("HouseHunter/") and "github.com" in ua and "me@example.org" in ua
    assert "Mozilla" not in ua


def test_hosts_have_independent_pauses():
    web = FakeWeb(
        {
            "https://a.org/robots.txt": ROBOTS_OK,
            "https://b.org/robots.txt": ROBOTS_OK,
            "https://a.org/1": b"x",
            "https://b.org/1": b"y",
        }
    )
    c = client(web)
    c.get("https://a.org/1")
    slept = len(web.slept)
    c.get("https://b.org/1")
    assert len(web.slept) == slept + 1  # only b.org's own robots -> page pause


def test_crawl_delay_raises_the_pause():
    web = FakeWeb(
        {
            "https://a.org/robots.txt": b"User-agent: *\nCrawl-delay: 12\n",
            "https://a.org/1": b"x",
        }
    )
    client(web).get("https://a.org/1")
    assert web.calls[1][2] - web.calls[0][2] >= 12


def test_robots_disallow_and_unreadable_robots():
    web = FakeWeb(
        {
            "https://a.org/robots.txt": ROBOTS_OK,
            "https://b.org/robots.txt": RawResponse(503, "https://b.org/robots.txt", {}, b""),
            "https://c.org/robots.txt": FetchError("connection refused"),
            "https://d.org/robots.txt": RawResponse(401, "https://d.org/robots.txt", {}, b""),
            "https://e.org/robots.txt": RawResponse(404, "https://e.org/robots.txt", {}, b""),
            "https://e.org/1": b"ok",
        }
    )
    c = client(web)
    with pytest.raises(Disallowed, match="does not allow"):
        c.get("https://a.org/private/1")
    with pytest.raises(Disallowed, match="HTTP 503"):
        c.get("https://b.org/1")
    with pytest.raises(Disallowed, match="could not be read"):
        c.get("https://c.org/1")
    with pytest.raises(Disallowed):
        c.get("https://d.org/1")
    assert c.get("https://e.org/1").text() == "ok"  # no robots.txt: allowed
    # robots.txt is read once per host
    assert web.urls().count("https://b.org/robots.txt") == 1
    with pytest.raises(Disallowed):
        c.get("https://b.org/2")
    assert web.urls().count("https://b.org/robots.txt") == 1


@pytest.mark.parametrize("status", [403, 429])
def test_block_status_stops_the_host_for_the_run(status):
    web = FakeWeb(
        {
            "https://a.org/robots.txt": ROBOTS_OK,
            "https://a.org/1": RawResponse(status, "https://a.org/1", {}, b""),
            "https://a.org/2": b"never fetched",
        }
    )
    c = client(web)
    with pytest.raises(Blocked, match=str(status)):
        c.get("https://a.org/1")
    with pytest.raises(Blocked, match="blocked for this run"):
        c.get("https://a.org/2")
    assert "https://a.org/2" not in web.urls()
    assert "a.org" in c.blocked_hosts()


def test_verification_page_is_a_block_but_a_contact_form_captcha_is_not():
    wall = b"<html><head><title>Just a moment...</title></head></html>"
    form = (
        b"<html><head><title>Apartamento 2 quartos</title></head>"
        b'<div class="g-recaptcha"></div></html>'
    )
    web = FakeWeb(
        {"https://a.org/robots.txt": ROBOTS_OK, "https://a.org/1": form, "https://a.org/2": wall}
    )
    c = client(web)
    assert c.get("https://a.org/1").ok
    with pytest.raises(Blocked, match="verification page"):
        c.get("https://a.org/2")
    assert looks_blocked(b"<title>Access Denied</title>")
    assert not looks_blocked(b"<title>Apartamento</title><p>captcha no formulario</p>")


def test_block_while_reading_robots_stops_the_host():
    web = FakeWeb(
        {"https://a.org/robots.txt": RawResponse(429, "https://a.org/robots.txt", {}, b"")}
    )
    c = client(web)
    with pytest.raises(Blocked):
        c.get("https://a.org/1")
    with pytest.raises(Blocked):
        c.get("https://a.org/2")
    assert len(web.calls) == 1


def test_request_cap_counts_robots_and_pages():
    pages = {"https://a.org/robots.txt": ROBOTS_OK} | {f"https://a.org/{i}": b"x" for i in range(5)}
    web = FakeWeb(pages)
    c = client(web, max_requests_per_host=3)
    c.get("https://a.org/0")
    c.get("https://a.org/1")
    with pytest.raises(BudgetExhausted):
        c.get("https://a.org/2")
    assert c.requests_made("a.org") == 3


def test_cache_reuses_fresh_pages_without_requests(tmp_path):
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK, "https://a.org/1": b"x"})
    c = client(web, cache_dir=tmp_path)
    first = c.get("https://a.org/1")
    again = client(web, cache_dir=tmp_path).get("https://a.org/1")
    assert not first.from_cache and again.from_cache and again.body == b"x"
    assert web.urls().count("https://a.org/1") == 1

    web.wall += timedelta(hours=25)  # older than the default 24 h
    stale = client(web, cache_dir=tmp_path).get("https://a.org/1")
    assert not stale.from_cache
    assert web.urls().count("https://a.org/1") == 2


def test_errors_are_returned_and_not_cached(tmp_path):
    web = FakeWeb(
        {
            "https://a.org/robots.txt": ROBOTS_OK,
            "https://a.org/gone": RawResponse(410, "https://a.org/gone", {}, b""),
        }
    )
    c = client(web, cache_dir=tmp_path)
    assert c.get("https://a.org/gone").status == 410
    assert c.get("https://a.org/gone").status == 410
    assert web.urls().count("https://a.org/gone") == 2


def test_zero_cache_hours_disables_the_cache(tmp_path):
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK, "https://a.org/1": b"x"})
    c = client(web, cache_dir=tmp_path, cache_max_age=timedelta(0))
    c.get("https://a.org/1")
    c.get("https://a.org/1")
    assert web.urls().count("https://a.org/1") == 2
    assert not any(tmp_path.rglob("*.body"))


def test_redirects_check_the_target_host():
    web = FakeWeb(
        {
            "https://a.org/robots.txt": ROBOTS_OK,
            "https://b.org/robots.txt": b"User-agent: *\nDisallow: /\n",
            "https://a.org/1": RawResponse(301, "https://a.org/1", {"location": "/2"}, b""),
            "https://a.org/2": b"moved",
            "https://a.org/3": RawResponse(
                302, "https://a.org/3", {"location": "https://b.org/x"}, b""
            ),
        }
    )
    c = client(web)
    r = c.get("https://a.org/1")
    assert r.text() == "moved" and r.final_url == "https://a.org/2"
    with pytest.raises(Disallowed):
        c.get("https://a.org/3")
    assert "https://b.org/x" not in web.urls()


def test_only_http_urls():
    c = client(FakeWeb({}))
    for url in ("file:///etc/passwd", "ftp://a.org/x", "a.org/x"):
        with pytest.raises(FetchError, match="only http"):
            c.get(url)


def test_network_errors_surface_as_fetch_errors():
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK, "https://a.org/1": FetchError("timeout")})
    with pytest.raises(FetchError, match="timeout"):
        client(web).get("https://a.org/1")


def test_collector_can_report_its_own_block():
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK, "https://a.org/1": b"x"})
    c = client(web)
    c.mark_blocked("https://a.org/login", "login wall")
    with pytest.raises(Blocked, match="login wall"):
        c.get("https://a.org/1")
    assert web.calls == []


# -- regressions from the stage 1 review ----------------------------------------


def test_delay_below_the_minimum_is_refused():
    for delay in (0, 1.9, float("nan")):
        with pytest.raises(ValueError, match="at least 2"):
            client(FakeWeb({}), delay_seconds=delay)


def test_contact_must_be_one_line():
    with pytest.raises(ValueError, match="single line"):
        client(FakeWeb({}), contact="me@example.org\r\nX-Evil: 1")


def test_same_host_with_port_or_credentials_shares_the_block():
    web = FakeWeb(
        {
            "https://example.org/robots.txt": ROBOTS_OK,
            "https://example.org/1": RawResponse(403, "https://example.org/1", {}, b""),
        }
    )
    c = client(web)
    with pytest.raises(Blocked):
        c.get("https://example.org/1")
    for url in (
        "https://example.org:443/2",
        "https://user@EXAMPLE.org/3",
        "http://example.org:8080/4",
    ):
        with pytest.raises(Blocked):
            c.get(url)
    assert len(web.calls) == 2


def test_robots_redirect_is_followed():
    web = FakeWeb(
        {
            "https://a.org/robots.txt": RawResponse(
                301, "https://a.org/robots.txt", {"location": "https://www.a.org/robots.txt"}, b""
            ),
            "https://www.a.org/robots.txt": b"User-agent: *\nDisallow: /private/\n",
            "https://a.org/1": b"x",
        }
    )
    c = client(web)
    assert c.get("https://a.org/1").text() == "x"
    with pytest.raises(Disallowed):
        c.get("https://a.org/private/2")


def test_robots_redirect_loop_skips_the_site():
    loop = RawResponse(302, "https://a.org/robots.txt", {"location": "/robots.txt"}, b"")
    web = FakeWeb({"https://a.org/robots.txt": loop})
    with pytest.raises(Disallowed, match="redirected more than"):
        client(web).get("https://a.org/1")


def test_robots_403_blocks_the_host():
    web = FakeWeb({"https://a.org/robots.txt": RawResponse(403, "u", {}, b"")})
    c = client(web)
    with pytest.raises(Blocked):
        c.get("https://a.org/1")
    assert "a.org" in c.blocked_hosts()


@pytest.mark.parametrize("status", [200, 202, 404, 503])
def test_verification_page_blocks_whatever_the_status(status):
    wall = b"<html><head><title>Just a moment...</title></head></html>"
    web = FakeWeb(
        {
            "https://a.org/robots.txt": ROBOTS_OK,
            "https://a.org/1": RawResponse(status, "https://a.org/1", {}, wall),
            "https://a.org/2": b"never fetched",
        }
    )
    c = client(web)
    with pytest.raises(Blocked):
        c.get("https://a.org/1")
    with pytest.raises(Blocked):
        c.get("https://a.org/2")
    assert "https://a.org/2" not in web.urls()


def test_verification_page_served_as_robots_blocks_the_host():
    wall = b"<html><head><title>Just a moment...</title></head></html>"
    web = FakeWeb({"https://a.org/robots.txt": wall})
    with pytest.raises(Blocked):
        client(web).get("https://a.org/1")


@pytest.mark.parametrize(
    "meta",
    [
        '{"url": "https://a.org/1", "status": "x", "fetched_at": "2026-12-01T00:00:00+00:00"}',
        '{"url": "https://a.org/1", "status": 200, "fetched_at": "2026-12-01T00:00:00"}',
        "[1, 2]",
        "not json",
    ],
)
def test_damaged_cache_entry_is_a_miss(tmp_path, meta):
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK, "https://a.org/1": b"x"})
    client(web, cache_dir=tmp_path).get("https://a.org/1")
    (meta_path,) = tmp_path.rglob("*.json")
    meta_path.write_text(meta, encoding="utf-8")
    r = client(web, cache_dir=tmp_path).get("https://a.org/1")
    assert not r.from_cache and r.text() == "x"


def test_cache_write_failure_keeps_the_page(tmp_path):
    not_a_dir = tmp_path / "file"
    not_a_dir.write_text("x")
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK, "https://a.org/1": b"x"})
    assert client(web, cache_dir=not_a_dir).get("https://a.org/1").text() == "x"


def test_urllib_transport_wraps_protocol_errors(monkeypatch):
    import http.client

    from househunter import http as hh_http

    class Truncated:
        status = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, n):
            raise http.client.IncompleteRead(b"par", 10)

    monkeypatch.setattr(hh_http._OPENER, "open", lambda *a, **k: Truncated())
    with pytest.raises(FetchError, match="IncompleteRead"):
        hh_http.urllib_transport("https://a.org/1", {}, 1.0, 100)

    def bad_status(*a, **k):
        raise http.client.BadStatusLine("garbage")

    monkeypatch.setattr(hh_http._OPENER, "open", bad_status)
    with pytest.raises(FetchError):
        hh_http.urllib_transport("https://a.org/1", {}, 1.0, 100)


def test_client_applies_wildcard_rules():
    web = FakeWeb(
        {
            "https://a.org/robots.txt": b"User-agent: *\nAllow: /\nDisallow: /*?*\n",
            "https://a.org/list/": b"page 1",
        }
    )
    c = client(web)
    assert c.get("https://a.org/list/").text() == "page 1"
    with pytest.raises(Disallowed):
        c.get("https://a.org/list/?pg=2")
    assert "https://a.org/list/?pg=2" not in web.urls()


def test_very_long_crawl_delay_skips_the_site():
    web = FakeWeb({"https://a.org/robots.txt": b"User-agent: *\nCrawl-delay: 86400\n"})
    with pytest.raises(Disallowed, match="Crawl-delay of 86400"):
        client(web).get("https://a.org/1")
    assert web.slept == [] and len(web.calls) == 1


# -- downloads -----------------------------------------------------------------


def fake_downloader(files):
    def download(url, headers, timeout, dest, max_bytes):
        item = files.get(url)
        if isinstance(item, RawResponse):
            return item
        if item is None:
            return RawResponse(404, url, {}, b"")
        dest.write_bytes(item)
        return RawResponse(200, url, {"content-type": "application/octet-stream"}, b"")

    return download


def test_download_follows_robots_pause_and_redirects(tmp_path):
    web = FakeWeb({"https://a.org/robots.txt": b"User-agent: *\nDisallow: /private/\n"})
    files = {
        "https://a.org/f": RawResponse(302, "https://a.org/f", {"location": "/files/x.gpkg"}, b""),
        "https://a.org/files/x.gpkg": b"SQLite format 3\x00 data",
    }
    c = client(web, downloader=fake_downloader(files))
    path = c.download("https://a.org/f", tmp_path / "layers" / "x.gpkg")
    assert path.read_bytes().startswith(b"SQLite")
    assert not list(tmp_path.rglob("*.part"))
    with pytest.raises(Disallowed):
        c.download("https://a.org/private/y", tmp_path / "y")
    assert not (tmp_path / "y").exists()


def test_failed_download_leaves_no_file(tmp_path):
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK})
    c = client(web, downloader=fake_downloader({}))
    with pytest.raises(FetchError, match="404"):
        c.download("https://a.org/missing", tmp_path / "m")
    assert not (tmp_path / "m").exists() and not list(tmp_path.glob("*.part"))


def test_download_of_a_verification_page_is_a_block(tmp_path):
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK})

    def download(url, headers, timeout, dest, max_bytes):
        dest.write_bytes(b"<title>Just a moment...</title>")
        return RawResponse(200, url, {"content-type": "text/html"}, b"")

    c = client(web, downloader=download)
    with pytest.raises(Blocked):
        c.download("https://a.org/f", tmp_path / "f")
    assert not (tmp_path / "f").exists()


def test_challenge_page_saved_as_a_binary_file_is_still_a_block(tmp_path):
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK})

    def download(url, headers, timeout, dest, max_bytes):
        dest.write_bytes(b"<html><title>Just a moment...</title></html>")
        return RawResponse(200, url, {"content-type": "application/octet-stream"}, b"")

    with pytest.raises(Blocked):
        client(web, downloader=download).download("https://a.org/f", tmp_path / "f")
    assert not (tmp_path / "f").exists()


def test_truncated_download_is_rejected(tmp_path, monkeypatch):
    from househunter import http as hh_http

    class Short:
        status = 200
        headers = {"Content-Length": "1000"}

        def __init__(self):
            self.chunks = [b"x" * 300]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, n=-1):
            return self.chunks.pop() if self.chunks else b""

    monkeypatch.setattr(hh_http._OPENER, "open", lambda *a, **k: Short())
    with pytest.raises(FetchError, match="incomplete download"):
        hh_http.urllib_downloader("https://a.org/f", {}, 1.0, tmp_path / "f.part", 10_000)


def test_download_into_an_unwritable_place_is_a_fetch_error(tmp_path):
    (tmp_path / "layers").write_text("a file where a folder should be")
    web = FakeWeb({"https://a.org/robots.txt": ROBOTS_OK})
    c = client(web, downloader=fake_downloader({"https://a.org/f": b"data"}))
    with pytest.raises(FetchError, match="cannot write"):
        c.download("https://a.org/f", tmp_path / "layers" / "f")
