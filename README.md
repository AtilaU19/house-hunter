# House Hunter

[Português](README.pt-BR.md)

Find real estate listings for rent or purchase, remove duplicates across sites,
check location, flood risk and access to the places that matter to you, score
each property, and keep everything in a Google Sheet with an interactive map.

> **Status: first version, not yet released.** Every step of the
> [roadmap](#roadmap) exists and is tested, and rent and purchase searches were
> run against real sites of the example region, up to the `.xlsx` file. Writing
> to a real Google Sheet and the map inside it are still to be checked. Known
> limitations are listed in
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

House Hunter can also be used as a program with a window of its own, with no Python and no
terminal: see
[House Hunter on Windows](docs/windows.md) and [on Linux](docs/linux.md).

From the code, it requires Python 3.10 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/house-hunter app --language en    # opens House Hunter in your browser
```

The page asks for your criteria, searches the sites and shows the homes in a list
and on a map; see [The page in your browser](#the-page-in-your-browser).

### In the terminal

Everything the page does is also a command:

```bash
.venv/bin/house-hunter init --language en   # asks for your criteria, writes config/local.yaml
.venv/bin/house-hunter all                  # runs every step, from the sites to the .xlsx file
```

`house-hunter init` asks its questions in the terminal (Portuguese by default),
checks each answer, writes the file only after you confirm the summary and never
overwrites one. It covers the common choices; the
[example files](#configuration) show every key, and you can edit the file or
copy an example instead. `config/local.yaml` and the `data/` folder are ignored
by git.

A search is for rent or for purchase, never both. To keep one of each, give the
second its own file (the purchase file has its own data folder) and name it in
each command:

```bash
.venv/bin/house-hunter -c config/local-buy.yaml init --language en   # also ignored by git
.venv/bin/house-hunter -c config/local-buy.yaml all
```

Each step of `all` is also a command, and `house-hunter check-config` validates
the file. After changing the criteria, `house-hunter all --skip-sites` applies them to
the listings already stored, without asking the sites anything.

`house-hunter collect` reads the search results of every site in `sources`
(`--source guarida` for one site) and records them in the local state.
`house-hunter read` then reads the page of each new or outdated listing that
still fits the search (description, the site's feature list, fees) and extracts
features from the text. `house-hunter dedup` finds which listings are the same
property (on several sites, or twice on one) and which share a building.
`house-hunter locate` places each listing in its official neighborhood from its
coordinates, and `house-hunter flood` measures its distance to each flood map the
search chose (both download their public layers once into the layers folder; see
[Flood maps](#flood-maps)).
`house-hunter prices` reads the city's real sales into a reference price per m²
for each neighborhood, for purchase searches that ask for it (see
[Purchase searches](#purchase-searches)). `house-hunter transit` finds the direct
line from each listing to the places that ask for one (see
[Places and transit](#places-and-transit)).
`house-hunter score` applies the filters, scores each property and ranks them.
`house-hunter sheet` writes the ranking to the `.xlsx` file and, when configured,
to a Google Sheet; `house-hunter all` runs every step in
order (it locates the listings before reading them, so that the pages read are
those of the most promising ones).
`house-hunter status` shows how many listings are
active or gone and the latest collection runs.

## The page in your browser

`house-hunter app`, run from the House Hunter folder, opens a page with two parts:

- **Criteria**: every question of the search, for rent or purchase: price, size,
  places that matter to you (marked on a map), neighborhood tiers, flood maps and
  their distances, points and sites. It creates searches and edits the ones in
  `config/local*.yaml`, the same files the terminal uses. An existing file is copied
  to `config/backups/` before each change.
- **Homes**: the homes that pass, in a list and on a map, with the reason for each
  score, what is still to confirm, the flood maps drawn over the city and the link of
  each listing. The ones outside the criteria can be shown too, each with its reason. **Download
  files** gives the spreadsheet (`.xlsx`) and [the map to install inside
  it](#the-map-inside-the-spreadsheet), with instructions.

**Search the sites** runs every step and can take from minutes to more than an
hour, since each site is asked for one page at a time, with a pause. **Apply the
criteria again** only applies them to the listings already stored. One run goes at a
time, the page shows how far it is, and it can be stopped. Closing the program
(Ctrl+C in the terminal) stops the run too.

The page is served by your own computer, only to your own computer, and has no
account: the address printed in the terminal carries a key that changes every time
the program opens, so do not share it. Your criteria and results stay in your
folder, unless you fill in a Google Sheet to receive them too. The background of the map comes from OpenStreetMap, which therefore sees which
areas you look at. `--port` chooses the port and `--no-browser` only prints the
address.

It is made to work with the keyboard alone, with a screen reader, on narrow screens and
with the system's high contrast and reduced motion. The list has every home of the map in
text.

## Collectors

| Site | Rent | Purchase | How it is read | Notes |
|---|---|---|---|---|
| Guarida | yes | not yet | JSON data of the search page | 15 results per page and no page parameter: the price range is split until each part fits in one page |
| Auxiliadora Predial | yes | yes | page data, with the schema.org JSON-LD as fallback | 22 results per page; every kind of home is read and the types are filtered later; agency and agent contacts on the page are never read |
| Leindecker | yes | yes | the listing cards of the search pages (rendered page elements); the listing page's JSON-LD | one search per property type; no coordinates: neighborhood and flood stay to confirm |
| Máffer Imóveis (Jetimob platform) | yes | no: its purchase address answers "not found" | page data of the search and listing pages; the sitemap | a search shows at most 64 results, so the other rentals come from the sitemap and are filled in by the read step; any other Jetimob site is a few lines in the region file |
| Foxter | no: it only sells | yes | page data of the search and listing pages | a search shows its first 24 results and the rest come from an address its `robots.txt` disallows, so the search is split by neighborhood, area and price until each part fits; coordinates only on the listing page |

Which other sites were checked, and why each one is collected or not, is in
[docs/sources.md](docs/sources.md).

A site that does not support the mode of the search ends its run as partial,
with that reason, and the others go on. With `neighborhoods.only_listed`, Auxiliadora and
Leindecker are searched one neighborhood at a time instead of the whole city,
and Foxter with the names of all of them, split as far as needed.

A collector reads the search results (price, fees, area, rooms, address,
coordinates); the read step reads each listing page. A run counts as complete only when it read as many listings as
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
neighborhood (at least 5), or the city's real sales in a purchase search that
asks for them. Each property is shown once, through its listing
with the best result, and at most `dedup.max_per_building` per building.

Two listings are joined as one property only on positive evidence: the same
building (same address, or coordinates a few meters apart) with the same area
and a close price, or the same text. A missing value never joins them, two
listings with different bedrooms never join, and two units of one building on
the same site stay apart unless their texts are copies.

Features read from each listing page are tri-state: yes when the text or the
site states it, no only when the text says so ("sem elevador"), unknown
otherwise. Bedrooms count only when the text says "dormitórios"; a dependência,
sótão or reversible room leaves the count to be confirmed.
Chaves na Mão, QuintoAndar and Lopes are not supported: their terms of use
forbid automated collection.

## Places and transit

A search can hold any number of `places` that matter to you: work, a hospital, a
school. None is needed. Each one is reached when the property is within
`max_straight_km` or, with `max_walk_to_stop_m`, when a single vehicle links
them, with no transfer, walking at most that much at each end and taking at most
`max_transit_minutes` (optional). The same walk, straight to the place, is also
enough. A property that reaches a required place in
neither way fails; with `required: false` the place only counts in the `access`
points. A listing without coordinates stays to confirm.

`house-hunter transit` reads the region's published schedule (GTFS), downloaded
again after 30 days, and the spreadsheet shows the line, the estimated minutes
door to door and where to board.

## Flood maps

The region file offers maps, and each search, rent or purchase, chooses the ones
that matter in `flood.maps`, each with its own demand:

```yaml
flood:
  enabled: true
  maps:
    observed_2024: {min_distance_m: 350}                    # closer fails
    flood_1941: {min_distance_m: 0}                         # only inside the area fails
    simulation_6_0m: {min_distance_m: 200, required: false} # only counts points
```

Without `min_distance_m`, a map uses the region's default distance. Without
`maps`, the search uses the region's default maps. `min_distance_m: {observed_2024: 350}`
right under `flood` is a short form with only the distances: it chooses too, so a
map it does not name is not used.

With points in `scoring.weights.flood`, a property gets none at the minimum
distance (or closer) and all of them from three times that distance on; the map
where it is worst decides. A map with `required: false` fails nothing. After
choosing other maps, run `house-hunter flood` again: until then their distance is
to confirm.

Porto Alegre offers these; `house-hunter check-config` lists them too:

| Map | What it shows |
|---|---|
| `observed_2024` | the area hit in May 2024, observed on May 6 (a default map) |
| `simulation_5_3m` | the May 2024 level, 5.30 m, simulated (a default map) |
| `flood_2015`, `flood_1967`, `flood_2023_sep`, `flood_2023_nov`, `flood_1941` | the levels of those floods, 2.94, 3.13, 3.18, 3.46 and 4.75 m, simulated |
| `simulation_5_0m`, `simulation_5_5m`, `simulation_6_0m`, `simulation_6_5m`, `simulation_7_0m` | scenarios with the water at that level |

## One set of criteria for rent and purchase

Places, flood maps, neighborhoods, `max_condo_fee`, `min_discount_pct` and every
scoring criterion work in both types of search. Only the price differs: the
ceiling of the monthly total (`max_monthly_total`) belongs to rent searches, and
the asking price ceilings and the reference from real sales to purchases. In a
rent search the discount compares the rent per m² with the listings of the
neighborhood.

## Purchase searches

With `search.mode: buy` the asking price takes the place of the monthly total.
`max_price` is required; the rest is optional:

- a higher `max_price_with_parking`.
- `min_discount_pct`: how far the price per m² must be below the neighborhood's
  reference, with a lower `min_discount_pct_with_parking`.
- `max_condo_fee`, and `max_condo_fee_exception`: a fee between the two is
  accepted with a parking space, or with a discount of at least
  `condo_fee_exception_discount_pct`.

`price_reference.source` says where the reference comes from. `listings` is the
median asking price of the collected listings. `sales` is the median of real
sales, from the file the region names in `sales_data` (in Porto Alegre, the
property transfer tax records, ITBI). `months`, `min_area_m2`, `max_area_m2`
and `max_year_built` choose which sales are comparable to what you look for,
and a neighborhood with fewer than `min_samples` of them has no reference: the
discount is then to confirm. `house-hunter prices` downloads the files and
computes the references; it downloads them again after 30 days. The region file
also says which kinds of building count (apartments, in Porto Alegre) and how
the city spells the neighborhoods it abbreviates.

Each search needs its own `data_dir`: a folder that holds rent listings refuses
a purchase search, and the other way round. `layers_dir` lets both share the
downloaded layers and sales files.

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

- `config/example.yaml`: a fully commented, fictitious rent search. Copy it to
  `config/local.yaml` and edit it.
- `config/example-buy.yaml`: the same for a purchase. Copy it to
  `config/local-buy.yaml`.
- `config/regions/<region>.yaml`: public data for a region (bounding box,
  official neighborhood boundaries, flood layers, real sales, transit schedule, supported sites and
  how each site writes the region in its URLs, under `source_settings`). Porto
  Alegre, Brazil, is included as the example region.

Configuration keys are in English, like the code. A key House Hunter does not
know, or one that belongs to the other mode, is an error: a misspelled filter
never passes in silence.

A search sets the mode (`rent` or `buy`), the mandatory filters, the places that
must be reachable, neighborhood priority tiers, the flood maps and their distances, the
scoring weights (adding up to 100) and the sites to collect from. By default a
neighborhood that no tier names still passes, with fewer points; with
`neighborhoods.only_listed: true` it fails.

`data_dir` (default `data`, relative to the folder you run the command from)
holds the local state database, `state.sqlite`, the page cache and, unless
`layers_dir` names another folder, the downloaded layers in `layers`. The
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
run. A page whose connection drops or times out is asked for once more, after
the same pause. A site whose `robots.txt` cannot be read is skipped; one
that answers it with 403 or 429 counts as a block.

### Another city

`house-hunter region "Canoas, RS"` writes `config/regions/canoas_rs.yaml` for
any Brazilian city, from public data of IBGE, the national statistics office:
the city's bounding box and its official neighborhoods (Census 2022). It then
asks each site that has its own collector for one page of homes for rent (for
sale, when the site only sells) and keeps the sites that show listings in that
city. Like `init`, it never overwrites a file, and `init` then offers the new city.

What the public data does not give is reported and stays off until you add it
to the region file by hand, copying the matching section of
`config/regions/porto_alegre.yaml`:

- **no flood layers**: no flood criterion;
- **no real sales**: a purchase is compared with the other listings
  (`price_reference.source: listings`);
- **no transit schedule**: places count by straight-line distance only;
- **no neighborhoods** (IBGE has none for the Federal District, Tocantins and
  many small cities): the neighborhood stays to confirm, and so do the tiers
  that name neighborhoods.

A city that none of these sites serves needs a site of its own in `sources`,
such as an agency on a [supported platform](docs/sources.md#platforms), or
listings brought by the [assisted import](#assisted-import).

### The spreadsheet

`house-hunter sheet` writes one row per property to the tab `output.tab`, with
column names in `output.language` (`en` or `pt-BR`). Rows are matched by the ID
column. House Hunter writes only its own columns: any other column (Status,
visit notes, anything you add) is kept as it is, attached to its row, and a
property that goes offline keeps its row, marked as offline. When two rows turn
out to be the same property, one goes on and the other stays with your notes,
marked as repeated and pointing to it. A tab that already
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
| 10 | Purchase searches: collection, discount against real sales, condominium fee exception ✅ |
| 11 | Direct transit line from each property to the places you choose ✅ |
| 12 | `house-hunter init`: terminal questions that write the search file ✅ |
| 13 | `house-hunter region`: the region file of any Brazilian city, from IBGE data ✅ |
| 14 | `house-hunter app`: criteria, runs, results and map in a page of your browser ✅ |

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
- Real sales (property transfer tax records, ITBI), used only by purchase
  searches with `price_reference.source: sales`: Prefeitura de Porto Alegre,
  CC BY (<https://dadosabertos.poa.br>). The downloaded files, with each sale,
  stay in the layers folder (ignored by git); the results use only the median
  per neighborhood.
- Transit schedule (GTFS), used only by places with `max_walk_to_stop_m`:
  Prefeitura de Porto Alegre / EPTC, CC BY (<https://dadosabertos.poa.br>).
- City limits and Census 2022 neighborhoods, used only by the regions
  `house-hunter region` writes: IBGE (<https://www.ibge.gov.br>), files it
  declares public.
- Map data © OpenStreetMap contributors, ODbL (map tiles); map library
  Leaflet 1.9.4 (BSD-2-Clause), included unchanged for the page of
  `house-hunter app`, with its [license](src/househunter/templates/leaflet-LICENSE.txt).

There is no geocoding: most sites state coordinates, and the public Nominatim
service disallows automated search in its robots.txt. A listing without
coordinates gets no neighborhood and no flood distance.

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
