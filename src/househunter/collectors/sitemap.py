"""Listing addresses from a site's sitemap.

A sitemap is the list of pages a site publishes for search engines, named in
its robots.txt. Some sites show only part of their listings in a search (a cap
on results, or a search that robots.txt disallows) but list every listing page
in the sitemap. The address of a listing page often states what it is (type,
bedrooms, rent or sale, city); the rest is read from the page itself in the
read step.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable

from househunter.collectors.base import CollectorError
from househunter.http import PoliteClient

_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.IGNORECASE)
MAX_SITEMAPS = 10  # child sitemaps read from one index


def locations(xml: str) -> list[str]:
    return [html.unescape(loc) for loc in _LOC.findall(xml)]


def is_index(xml: str) -> bool:
    return "<sitemapindex" in xml[:4000].lower()


def _fetch(client: PoliteClient, url: str) -> str:
    response = client.get(url, cache=False)
    if response.status != 200:
        raise CollectorError(f"HTTP {response.status} for {url}")
    return response.text()


def page_urls(
    client: PoliteClient,
    sitemap_url: str,
    keep: Callable[[str], bool],
    *,
    child: Callable[[str], bool] = lambda url: True,
) -> tuple[list[str], list[str]]:
    """(page addresses that ``keep`` accepts, problems). An index is followed
    into the child sitemaps that ``child`` accepts, at most MAX_SITEMAPS of
    them. Raises FetchError or CollectorError when the first file fails."""
    first = _fetch(client, sitemap_url)
    problems: list[str] = []
    if not is_index(first):
        return [u for u in locations(first) if keep(u)], problems
    children = [u for u in locations(first) if child(u)]
    if len(children) > MAX_SITEMAPS:
        problems.append(f"read {MAX_SITEMAPS} of {len(children)} sitemaps")
        children = children[:MAX_SITEMAPS]
    found: list[str] = []
    for url in children:
        found += [u for u in locations(_fetch(client, url)) if keep(u)]
    return list(dict.fromkeys(found)), problems
