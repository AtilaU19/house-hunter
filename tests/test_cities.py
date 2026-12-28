"""Which sites serve a city: invented listings, no network."""

from __future__ import annotations

import pytest

from househunter import cities
from househunter.cli import main
from househunter.collectors.base import CollectResult
from househunter.models import Listing
from househunter.regions import RegionError


def listing(code, city=None, url="https://site.example/imovel/1"):
    return Listing(source="site", source_id=code, url=url, city=city)


def fake_site(listings, note="", error=None):
    class Site:
        modes = ("rent",)
        seen = []

        @staticmethod
        def city_location(city, uf):
            return f"{city}-{uf}"

        def collect(self, client, search):
            Site.seen.append((client, search))
            if error:
                raise error
            result = CollectResult(note=note)
            for item in listings:
                result.add(item)
            return result

    return Site


def run(monkeypatch, sites):
    monkeypatch.setattr(cities, "COLLECTORS", sites)
    lines = []
    found = cities.find_sources("Vale Açu", "RS", new_client=object, report=lines.append)
    return found, lines


def test_a_site_with_listings_of_the_city_is_found(monkeypatch):
    site = fake_site([listing("1", "VALE ACU"), listing("2", "Vale Açu"), listing("3", "Outra")])
    found, _ = run(monkeypatch, {"one": site})
    assert found == {"one": {"location": "vale-acu-rs"}}
    assert site.seen[0][1].settings == {"location": "vale-acu-rs"}


@pytest.mark.parametrize(
    "site",
    [
        fake_site([]),
        fake_site([], note="stopped: HTTP 404"),
        fake_site([listing("1", "Outra"), listing("2", "Outra"), listing("3", "Vale Açu")]),
        fake_site([], error=ValueError("layout")),
    ],
)
def test_other_answers_leave_the_site_out_and_say_why(monkeypatch, site):
    good = fake_site([listing("1", "Vale Açu")])
    found, lines = run(monkeypatch, {"bad": site, "good": good})
    assert list(found) == ["good"]
    assert any(line.startswith("bad:") for line in lines)


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://s.example/imovel/apartamento-no-bairro-x-em-vale-acu_12/", True),
        ("https://s.example/alugar/vale-acu/apartamento", True),
        ("https://s.example/imovel/apartamento-em-vale-acuado_12/", False),
        ("https://s.example/imovel/apartamento-em-outra_12/", False),
    ],
)
def test_the_address_tells_the_city_only_when_the_listing_does_not(url, expected):
    assert cities.in_city(listing("1", url=url), "Vale Açu") is expected
    assert cities.in_city(listing("1", city="Outra", url=url), "Vale Açu") is False


def test_region_command_uses_the_folder_of_the_configuration(tmp_path, monkeypatch, capsys):
    calls = []

    def fake(place, regions_dir, layers_dir, *, client, find_sources):
        calls.append((place, regions_dir, client.max_requests_per_host > 0))
        if place == "Nowhere":
            raise RegionError("the place must be 'City, UF'")
        return regions_dir / "x.yaml"

    monkeypatch.setattr("househunter.cli.run_region", fake)
    # No configuration is needed: this command comes before there is one.
    config = str(tmp_path / "local.yaml")
    assert main(["-c", config, "region", "Vale Açu, RS"]) == 0
    assert calls[0] == ("Vale Açu, RS", tmp_path / "regions", True)
    assert main(["-c", config, "region", "Nowhere"]) == 1
    assert "City, UF" in capsys.readouterr().err
