# House Hunter

*Caçador de Casas in Portuguese.*

[Português](README.pt-BR.md)

Find real estate listings for rent or purchase, remove duplicates across sites,
check location, flood risk and access to the places that matter to you, score
each property, and keep everything in a Google Sheet with an interactive map.

> **Status: first version, not yet released.** Every step of the
> [roadmap](#roadmap) exists and is tested, but the whole pipeline has not yet
> been run end to end against the real sites. Purchase searches are not
> collected yet. Known limitations are listed in
> [docs/known-limitations.md](docs/known-limitations.md).

## Design principles

Every step follows these rules; each commit is reviewed against them.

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

`house-hunter collect` reads the search results of every site in `sources`
(`--source guarida` for one site) and records them in the local state.
`house-hunter read` then reads the page of each new or outdated listing that
still fits the search (description, the site's feature list, fees) and extracts
features from the text. `house-hunter dedup` finds which listings are the same
property (on several sites, or twice on one) and which share a building.
`house-hunter locate` places each listing in its official neighborhood from its
coordinates, and `house-hunter flood` measures its distance to each flood layer
(both download their public layers once into `data_dir/layers`).
`house-hunter score` applies the filters, scores each property and ranks them.
`house-hunter sheet` writes the ranking to the `.xlsx` file and, when configured,
to a Google Sheet; `house-hunter all` runs every step in
order (it locates the listings before reading them, so that the pages read are
those of the most promising ones).
`house-hunter status` shows how many listings are
active or gone and the latest collection runs.

## Collectors

| Site | How it is read | Notes |
|---|---|---|
| Guarida | JSON data of the search page | 15 results per page and no page parameter: the price range is split until each part fits in one page |
| Auxiliadora Predial | page data, with the schema.org JSON-LD as fallback | 22 results per page; every kind of home is read and the types are filtered later; agency and agent contacts on the page are never read |
| Leindecker | the listing cards of the search pages (rendered page elements); the listing page's JSON-LD | one search per property type; no coordinates: neighborhood and flood stay to confirm |
| Máffer Imóveis (Jetimob platform) | page data of the search and listing pages; the sitemap | a search shows at most 64 results, so the other rentals come from the sitemap and are filled in by the read step; any other Jetimob site is a few lines in the region file |

Which other sites were checked, and why each one is collected or not, is in
[docs/sources.md](docs/sources.md).

All read rent searches only for now. A collector reads the search results
(price, fees, area, rooms, address, coordinates); stage 3 will read each
listing page. A run counts as complete only when it read as many listings as
the site says it has; anything less (or more) is recorded as partial, with the
reason. A fee or rent printed as 0 is kept as not informed, since sites print 0
both for "none" and for "not filled in". Search and listing pages are never
cached: results change, and listing pages can carry the agent's contacts.

A property fails a filter only when a stated value breaks it (rent above the
budget, too few bedrooms, closer to a flood layer than the minimum); an unknown
value never fails it and is listed as "to confirm". When the listing text was
not read, or the page had none, what only the text can tell (bedrooms in
words, elevator, floor, renovation) is one note, "listing text (not read)" or
"listing text (empty)". Score points come only from
stated values, weighted as the configuration says. The price reference is the
median price per m² of the collected listings in the same official
neighborhood (at least 5). Each property is shown once, through its listing
with the best result, and at most `dedup.max_per_building` per building.

Two listings are joined as one property only on positive evidence: the same
building (same address, or coordinates a few meters apart) with the same area
and a close rent, or the same text. A missing value never joins them, two
listings with different bedrooms never join, and two units of one building on
the same site stay apart unless their texts are copies.

Features read from each listing page are tri-state: yes when the text or the
site states it, no only when the text says so ("sem elevador"), unknown
otherwise. Bedrooms count only when the text says "dormitórios"; a dependência,
sótão or reversible room leaves the count to be confirmed.
Chaves na Mão, QuintoAndar and Lopes are not supported: their terms of use
forbid automated collection.

## Assisted import

Some sites refuse scripts (HTTP 403, a verification page) or forbid automated
collection in their terms; House Hunter does not work around that, and it
does not log in as you. Their listings can still join the search: browse the
site yourself, open each listing you like and save it ("Save page as",
HTML), then

```bash
house-hunter import ~/Downloads/listings/      # files or folders of .html pages
```

The import makes no request. It reads what each page states for search
engines: the schema.org data (price, area, bedrooms, bathrooms, address, map
point) and the page's address and description. What a page does not state
(often the condominium fee and property tax) stays to confirm, and a price
counts only when the page's address says whether it is rent or sale. Each
site becomes a source named after its address (`zapimoveis`, `imovelweb`...),
and the next steps (dedup, locate, score, sheet) treat its listings like any
other. A site that has a collector is refused: collect it instead. Two
saved files of the same listing import once, and a value the page states
differently for two listings (a "similar listings" block) stays to confirm. The list
of surveyed sites and which ones need this is in
[docs/sources.md](docs/sources.md).

## Configuration

- `config/example.yaml`: a fully commented, fictitious search. Copy it to
  `config/local.yaml` and edit it.
- `config/regions/<region>.yaml`: public data for a region (bounding box,
  official neighborhood boundaries, flood layers, open data, supported sites and
  how each site writes the region in its URLs, under `source_settings`). Porto
  Alegre, Brazil, is included as the example region.

Configuration keys are in English, like the code.

A search sets the mode (`rent` or `buy`), the mandatory filters, the places that
must be reachable, neighborhood priority tiers, flood distance thresholds, the
scoring weights (adding up to 100) and the sites to collect from.

`data_dir` (default `data`, relative to the folder you run the command from)
holds the local state database, `state.sqlite`, and the page cache. The
database keeps every listing seen, when it was first and last seen, and each
price observed. A listing is marked as gone only after a run of its site that
went through to the end: a run stopped by a block or an error marks nothing,
and neither does a run that found no listing at all (more likely a changed page
than a site emptied overnight).

The `http` section sets the pause between requests to the same site
(`delay_seconds`, at least 2; a longer `Crawl-delay` in `robots.txt` wins, and a
site asking for more than 60 seconds is skipped), the
maximum number of requests per site in one run, an optional contact added to
the User-Agent, and how long downloaded pages are reused (`cache_hours`; `0`
turns the cache off). `read.max_pages_per_site` limits the listing pages read
per site in one run (`max_requests_per_site` still applies): the best listings go first and the others wait for the next
run. A site whose `robots.txt` cannot be read is skipped; one
that answers it with 403 or 429 counts as a block.

### The spreadsheet

`house-hunter sheet` writes one row per property to the tab `output.tab`, with
column names in `output.language` (`en` or `pt-BR`). Rows are matched by the ID
column. House Hunter writes only its own columns: any other column (Status,
visit notes, anything you add) is kept as it is, attached to its row, and a
property that goes offline keeps its row, marked as offline. A tab that already
has data but no ID column was not written by House Hunter and is refused, so an
existing sheet is never overwritten by mistake.

Two columns show the neighborhood: "Neighborhood (official)" comes from the
map point and counts in the score and filters; "Neighborhood (listing)" is what
the site states, unchecked, and is only shown. A column of yours with the name
of a House Hunter column is taken as House Hunter's: rename it first.

The `.xlsx` file (`output.xlsx_path`) is always written, with values only.
Every previous version is kept next to it as `<name>.<date-time>.xlsx`, and a
file with something a values-only rewrite would lose (formulas, merged cells,
validation, conditional formatting, charts, comments) is refused instead of
flattened. In the Google Sheet only House Hunter's own cells are written, so
your cells, formulas and formatting there are never sent back.

To also write to a Google Sheet:

1. `pip install -e ".[sheets]"` (google-auth and requests).
2. Create a service account in Google Cloud, download its key file and keep it
   outside the repository; share the spreadsheet with the service account's
   e-mail (editor).
3. Put the spreadsheet id in `output.google_sheet_id` in `config/local.yaml`,
   and the key file path in the environment variable named by
   `output.credentials_env` (default `GOOGLE_APPLICATION_CREDENTIALS`).

Only that spreadsheet and tab are written.

### The map inside the spreadsheet

`house-hunter map` writes `Code.gs` and `Page.html` into `data_dir/map`. In the
spreadsheet, open Extensions > Apps Script, paste `Code.gs`, add an HTML file
named `Page` with `Page.html`, save, run `onOpen` once and authorize it (only
the spreadsheet's owner can). A menu then opens an interactive map of the
properties, colored by tier, with a list sorted by rank; each popup shows the
property's details, what is still to confirm, your own columns (Status, visit
notes) and a link to the listing.

The script only reads the spreadsheet. It finds the columns by name, so new
properties and your notes appear without generating the code again; generate
it again after changing `output.tab`, `output.language` or the places. The page
loads Leaflet 1.9.4 from unpkg (checked by its published hash) and map tiles
from OpenStreetMap.

## Roadmap

| Stage | Content |
|---|---|
| 0 | Project skeleton, configuration format and validation ✅ |
| 1 | Data model, local state between runs, polite HTTP client ✅ |
| 2 | First collectors (Guarida, Auxiliadora), rent searches ✅ |
| 3 | Reading each listing into structured fields ✅ |
| 4 | Duplicate detection ✅ |
| 5 | Official neighborhood and distance to flood layers ✅ |
| 6 | Filters, access to places, price reference and score ✅ |
| 7 | Google Sheets output that preserves your columns, plus `.xlsx` ✅ |
| 8 | Interactive map inside the sheet (Apps Script + Leaflet) ✅ |
| 9 | More collectors (Leindecker; QuintoAndar and Lopes refused by their terms) ✅ |

Known limitations, kept for later fixes, are listed in
[docs/known-limitations.md](docs/known-limitations.md).

## Data sources and attribution

The example region uses public data only, downloaded at run time and never
stored in this repository:

- Official neighborhood limits (Law 12,112/2016): Prefeitura de Porto Alegre,
  CC BY (<https://dadosabertos.poa.br>).
- Flood layers: UFRGS/IPH flood mapping v1.4, CC BY 4.0
  (<https://zenodo.org/records/14617475>): the area directly affected in May
  2024 and the hydrostatic simulation of the 5.30 m peak.
- Map data © OpenStreetMap contributors, ODbL (map tiles); map library
  Leaflet (BSD-2-Clause).

There is no geocoding: the listings of both sites carry coordinates, and the
public Nominatim service disallows automated search in its robots.txt. A
listing without coordinates gets no neighborhood and no flood distance.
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
