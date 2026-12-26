"""One collector per listing site, all returning the same CollectResult."""

from __future__ import annotations

from househunter.collectors.auxiliadora import AuxiliadoraCollector
from househunter.collectors.base import Collector, CollectResult, Search
from househunter.collectors.guarida import GuaridaCollector
from househunter.collectors.leindecker import LeindeckerCollector

COLLECTORS: dict[str, type] = {
    GuaridaCollector.name: GuaridaCollector,
    AuxiliadoraCollector.name: AuxiliadoraCollector,
    LeindeckerCollector.name: LeindeckerCollector,
}

__all__ = ["COLLECTORS", "Collector", "CollectResult", "Search"]
