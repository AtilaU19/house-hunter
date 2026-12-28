"""One collector per listing site, all returning the same CollectResult.

A site with its own collector is named in COLLECTORS. A site built on a
platform that serves many agencies is a source of the region file whose
settings name the platform (``platform: jetimob``) and the site's address.
"""

from __future__ import annotations

from househunter.collectors.auxiliadora import AuxiliadoraCollector
from househunter.collectors.base import Collector, CollectorError, CollectResult, Search
from househunter.collectors.foxter import FoxterCollector
from househunter.collectors.guarida import GuaridaCollector
from househunter.collectors.jetimob import JetimobCollector
from househunter.collectors.leindecker import LeindeckerCollector

COLLECTORS: dict[str, type] = {
    GuaridaCollector.name: GuaridaCollector,
    AuxiliadoraCollector.name: AuxiliadoraCollector,
    LeindeckerCollector.name: LeindeckerCollector,
    FoxterCollector.name: FoxterCollector,
}

PLATFORMS: dict[str, type] = {
    JetimobCollector.platform: JetimobCollector,
}


def collector_for(source: str, settings: dict[str, str]) -> Collector | None:
    """The collector of a source, or None when there is none yet. Raises
    CollectorError when the source names a platform with wrong settings."""
    if source in COLLECTORS:
        return COLLECTORS[source]()
    platform = settings.get("platform")
    if platform is None:
        return None
    if platform not in PLATFORMS:
        raise CollectorError(f"{source}: unknown platform '{platform}'")
    return PLATFORMS[platform](source, settings)


def supports_mode(source: str, settings: dict[str, str], mode: str) -> bool | None:
    """Whether the source's collector can run a "rent" or "buy" search; None when
    the source has no collector."""
    kind = COLLECTORS.get(source) or PLATFORMS.get(settings.get("platform", ""))
    return None if kind is None else mode in kind.modes


__all__ = [
    "COLLECTORS",
    "PLATFORMS",
    "Collector",
    "CollectResult",
    "CollectorError",
    "Search",
    "collector_for",
    "supports_mode",
]
