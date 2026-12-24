# House Hunter

*Caçador de Casas in Portuguese.*

[Português](README.pt-BR.md)

Find real estate listings for rent or purchase, remove duplicates across sites,
check location, flood risk and access to the places that matter to you, score
each property, and keep everything in a Google Sheet with an interactive map.

> **Status: early development.** Only the configuration format and its validation
> exist so far. The pipeline steps are being built one at a time (see
> [Roadmap](#roadmap)).

## Design principles

Every step is being built to these rules. The status note above says which
steps exist today.

- **No invented data.** Whatever a listing does not state is recorded as
  `N/I` (not informed) or `To confirm`, never guessed.
- **Polite collection.** One request at a time per site, with a pause between
  requests (minimum 2 seconds), a cache, `robots.txt` respected and an honest
  User-Agent. Collection stops at the first block (HTTP 403/429, CAPTCHA or
  verification page). House Hunter never works around a block, and sites that refuse
  automated access are not supported.
- **Your criteria are yours.** Budget, neighborhoods, places and scoring weights
  live in a configuration file that stays out of version control.
- **Your notes are safe.** Updating the sheet only touches the columns House Hunter
  manages. Columns such as *Status* and *Visit notes* are never overwritten.
- **Each step runs on its own.** Collection, reading, deduplication, location,
  flood, places, score, sheet and map are separate commands sharing a local
  database, which also records what is new, what changed price and what went
  offline between runs.

## Quick start

Requires Python 3.10 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp config/example.yaml config/local.yaml   # edit it with your own criteria
.venv/bin/house-hunter check-config
```

`config/local.yaml` and the `data/` folder are ignored by git.

## Configuration

- `config/example.yaml`: a fully commented, fictitious search. Copy it to
  `config/local.yaml` and edit it.
- `config/regions/<region>.yaml`: public data for a region (bounding box,
  official neighborhood boundaries, flood layers, open data, supported sites).
  Porto Alegre, Brazil, is included as the example region.

Configuration keys are in English, like the code.

A search sets the mode (`rent` or `buy`), the mandatory filters, the places that
must be reachable, neighborhood priority tiers, flood distance thresholds, the
scoring weights (adding up to 100) and the sites to collect from.

The Google Sheet id goes only in `config/local.yaml`. The service account key
file stays outside the repository; its path is read from the environment
variable named in `output.credentials_env`.

## Roadmap

| Stage | Content |
|---|---|
| 0 | Project skeleton, configuration format and validation ✅ |
| 1 | Data model, local state between runs, polite HTTP client |
| 2 | First collectors (Guarida, Auxiliadora, Chaves na Mão) |
| 3 | Reading each listing into structured fields |
| 4 | Duplicate detection |
| 5 | Geocoding, official neighborhood, flood layers, elevation |
| 6 | Access to places, price reference and score |
| 7 | Google Sheets output that preserves your columns, plus `.xlsx` |
| 8 | Interactive map inside the sheet (Apps Script + Leaflet) |
| 9 | More collectors |

## Data sources and attribution

The example region uses public data only, downloaded at run time and never
stored in this repository:

- Map data © OpenStreetMap contributors, ODbL. Geocoding through Nominatim,
  limited to one request per second as its usage policy requires.
- Flood layers: UFRGS/IPH flood mapping v1.4, CC BY 4.0
  (<https://zenodo.org/records/14617475>).
- Open data from the city of Porto Alegre (<https://dadosabertos.poa.br>).

Flood distances and transit times are estimates. Always confirm on site.

## Responsible use

You are responsible for complying with the terms of use of each site you collect
from. Keep the default pauses, collect only what you need, and do not
redistribute listing content or photos.

## Contributing

This project is maintained by a single person and is not accepting pull requests
for now. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
