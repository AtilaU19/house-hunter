# Known limitations

[Português](known-limitations.pt-BR.md)

Behavior that is known, judged acceptable for now and kept on record so it is
revisited later. Each item says why it was left as it is and what would fix it.
When one is fixed, remove it from this file and from the Portuguese version in
the same commit. Numbers are not reused, so a gap is a fixed item.

## HTTP client (`src/househunter/http.py`)

**L1. A cached page is still served after the site blocks or changes its
robots.txt.** The cache is read before any block or robots.txt check. No request
is sent, so nothing reaches the site, but a page that robots.txt now disallows
can still feed later steps until the cache expires (`http.cache_hours`).
*Fix:* check the host's block state and the stored robots.txt rules before
returning a cached page, or drop a host's cache entries when it blocks.

**L2. A 403 or 429 on robots.txt blocks the host instead of meaning "disallow
all".** RFC 9309 treats 4xx on robots.txt as "no rules"; this client is stricter
and treats 403/429 as a block, as on any page. The outcome (nothing is fetched)
is the same, but the exception raised is `Blocked`, not `Disallowed`.
*Fix:* none needed unless a collector must tell the two cases apart.

**L4. `site.test` and `www.site.test` are separate hosts.** Pause, cap and block
are kept per host name, as robots.txt is. A block on one name does not stop
requests to the other.
*Fix:* let a collector declare all the host names of its site, so they share one
state.

**L5. `Accept-Language` is fixed to Portuguese.** The header is set in code,
which suits the example region but not others.
*Fix:* read the language from the region file.

## Local state (`src/househunter/state.py`)

**L6. Two processes writing at the same time.** SQLite waits up to 5 seconds for
a lock; past that, the `database is locked` error is not turned into a
`StateError`. Steps are meant to run one at a time.
*Fix:* set a longer busy timeout and turn `sqlite3.OperationalError` into
`StateError` in every public method.

**L7. A run declared complete is trusted.** Only a complete run marks unseen
listings as gone. A run that found no listing at all marks nothing, but a
collector that reads only part of the results and still declares the run
complete would mark the rest as gone.
*Fix:* collectors compare the number of listings read with the total the site
reports, when it reports one, before declaring a run complete.

## Configuration

**L8. `data_dir` is relative to the folder the command runs from**, not to the
configuration file. Running from another folder creates a new, empty state.
*Fix:* resolve it against the configuration file's folder, or print the absolute
path in every command (`status` already does).

## Collectors (`src/househunter/collectors/`)

**L16. Purchases are collected from two sites.** Auxiliadora and Leindecker.
Guarida's purchase search was not verified and Máffer's purchase address
answered "not found" on 2026-12-28, so there a `buy` search ends as a partial run with that reason instead of guessing.
*Fix:* check Guarida's purchase search pages, and add sites that sell.

**L59. The property tax of a sale on Auxiliadora is to confirm.** The site
prints it without saying whether it is monthly or yearly, so it is kept as
stated in the listing's `extra` and is neither shown nor counted.

**L17. Guarida splits by whole reais.** When more than 15 listings share one
price, the search is read again sorted by smallest and by largest area, which
covers up to 30 of them when their areas differ. A rent with cents, more than
30 listings at one price, or tied listings that also share an area may not be
separated; the run then says how many were read and is partial.
*Fix:* split by a second filter (bedrooms or neighborhood) when prices tie.

**L18. Auxiliadora reads at most 100 pages**, and when only the JSON-LD is
available the site's total is unknown, so such a run is always partial.

**L19. Site filters are supersets.** Sites filter by rent, not by the monthly
total. A property type a site has no word for makes the search ask for every
type there, shops included. The configuration's filters are applied by a later step, not by the collector.

**L20. Layouts change without notice.** The collectors were checked against the
real pages on 2026-12-24 (saved locally, never committed); tests use invented
pages with the same structure. A layout change shows up as partial runs with the
reason in `house-hunter status`, not as wrong data.

**L21. A price or fee printed as 0, or below R$ 5, is "to confirm".** Agencies
type R$ 0.01 or R$ 1.00 when a value is unknown. This also hides a true zero (no
condominium, for example) and a property tax of a few reais per month until
someone confirms it. An area below 5 m² is not informed, for the same reason. A
wrong value above these limits (a condominium fee of R$ 10) is kept as stated.

**L57. "Other fees" are what each site states.** Guarida's are the
service fee plus one twelfth of the yearly fire insurance, which its total
leaves out; with either missing they stay to confirm. Auxiliadora's are what its
own total leaves after rent, condominium fee and property tax, 0 when less than
R$ 1 is left, and to confirm when one of those is; an insurance charged apart
and not in that total is not known.

**L58. A narrower search marks listings gone.** A complete run marks as gone
every listing of the site it did not see. After the budget, the property types
or the listed neighborhoods of the configuration are narrowed, listings still online but outside the new
search are marked too, and come back when the search is widened.

**L22. Every run reads the search pages again.** They are never cached, so a
second `collect` on the same day repeats the requests. This is on purpose:
results change, and raw pages hold contacts.

## Listing pages (`src/househunter/read.py`, `features.py`)

**L23. Features are read from the text by rules.** Elevator, floor, furnished,
pets, doorman, guarantor, sun and extras come from Portuguese phrases and the
site's own feature list. A feature the text words in an unusual way stays
unknown; one mentioned only in a photo is never seen. A building description
inside the listing text (amenities of the condominium) counts as stated.

**L24. Bedrooms in the text are a hint.** `bedrooms_stated` counts only
"dormitórios"; when the text never says it, or mentions a dependência, sótão or
reversible room, the count stays to be confirmed by a person (photos, visit).

**L25. Reading is spread over runs.** Each run reads at most
`read.max_pages_per_site` pages per site, new listings first and the best scores
ahead; the rest wait for the next run. `http.max_requests_per_site` still
applies, so the lower of the two counts. A listing whose search results already
break a filter is not read; one that only its old page ruled out is read again,
last. While the official neighborhood was not calculated, the one the site states
decides the order (with its expected discount), never the result: a listing
without coordinates passes with the neighborhood, flood distance and discount to
confirm until a page with a map point is read, so the first runs of a wide
search show many of them. A listing is read again only after `read.refresh_days`.

**L26. Only e-mails and phone numbers are masked in listing texts.** An agent's
name written in the description stays, since names cannot be told apart from
other words. The texts stay in the local state, which git ignores.

## Duplicates (`src/househunter/dedup.py`)

**L27. Thresholds are fixed in code.** Same building: same address, or 40 m
(15 m when both addresses are stated and differ); same unit: area within 3 m² or
5 %, price within 15 %, text similarity 0.6 (0.85 on one site). They are tuning,
not search criteria, so they are not in the configuration.

**L28. Neighboring buildings can look like one.** When a listing has
coordinates but no address, another building within 40 m with the same area and
a close rent is taken as the same building.

**L29. Above 2,000 active listings** located listings are compared only within
their address or 100 m grid cell (listings without location are still compared
by text with every listing).

**L30. Many listings at one address are slow.** Thousands of listings of one
building on several sites make grouping take tens of seconds, since every pair
is compared.

## Location and flood (`src/househunter/places.py`)

**L31. No geocoding.** Nominatim's robots.txt disallows `/search` and
Overpass's disallows `/api/`, so neither is used. A listing without coordinates
stays without neighborhood and flood distance ("to confirm").
*Fix:* a geocoding service whose terms and robots.txt allow automated use, or
the city's open street axes (number ranges per street segment). The axes were
checked on 2026-12-28 and would place few listings today: the ones without
coordinates mostly state no street, or a street without a number.

**L32. Site coordinates inside the region are trusted.** Coordinates outside
the region's bounding box are a site's default point (one site puts listings it
cannot place in another state) and are treated as unknown, with the original
pair kept in the listing's `extra`. Inside the region, some sites place a
listing at the street or neighborhood center rather than the building; such a
point can fall in a neighboring official neighborhood. Nothing tells the two
cases apart.

**L49. A default point inside the region is not detected.** If a site used,
say, the city center for listings it cannot place, many unrelated listings
would share that exact point and be taken at face value.
*Fix:* treat an exact point shared by many listings with different addresses
as unknown.

**L33. Flood distances are measured up to 20 km**; farther is recorded as
"farther than 20 km". The layers are estimates (see the README).

**L34. Layers are downloaded once and never refreshed.** The flood GeoPackage
is a download of about 220 MB; the flood step then keeps only the maps that the
region file names (about 28 MB for Porto Alegre), and their distances are
measured again once. To refresh a layer, or to use a map added to the region file
later, delete its file in the layers folder. Two region files that use the same
publication need different `flood_dataset.file` names, or each one drops the maps
of the other. A connection that drops is resumed within the same run (if the
server names no version of the file, only its size is compared); a run that ends
before the file is complete starts it again.

**L35. No elevation.** The roadmap's elevation item was not done; the flood
layers already encode the terrain for the scenarios offered.

**L66. The simulated flood maps are simple.** Except for `observed_2024`, the maps
of Porto Alegre are hydrostatic simulations by UFRGS/IPH, even the ones of past
floods. The publisher does not say whether they take walls, gates and pumps into
account, nor how far off they may be. Its glossary describes some of them with
another level than their name; the names were confirmed by the areas, each one
containing the area of the level below (941 listings compared on 2026-12-28).
Measuring takes a few seconds per map for 4,000 listings.

**L63. A generated region is a starting point.** Its neighborhoods are the ones
IBGE recorded in the 2022 Census, which can differ from the city's current law.
The sites are checked with one page of apartments for rent (for sale, when the
site never rents), on that day: a site that only sells there, or had nothing that
day, is left out. A site on a shared
platform is never found by itself.

## Score (`src/househunter/scoring.py`, `rank.py`)

**L36. Transit is one vehicle, estimated.** The direct line comes from the
region's published schedule (GTFS), with no transfer. Walking is the straight
distance plus 25 % at 4.8 km/h, the wait is half the average interval of a
Tuesday to Thursday (1 to 20 minutes), and the ride uses the stated times when
they are plausible, else a distance at 17 km/h. In Porto Alegre the file holds the
city's buses only: no metropolitan bus and no train, so a place reached only by
them shows no direct line. When a region has no schedule, the access stays to
confirm and the step says so.

**L37. For rent, the price reference comes from the listings themselves**, not
from real contracts: the median asking price per m² in the same official
neighborhood, with at least 5 listings (including the one being scored). A
purchase search uses the same unless `price_reference.source` is `sales`.

**L60. A reference from real sales is one number per neighborhood.** It does not
know the condition, the floor or the street of what was sold, and the value
declared for the tax can differ from the price paid. `price_reference` narrows
the sales by area, age and date for the whole search, not for each listing.
A listing without an official neighborhood has no reference, so its discount is
to confirm. The region file fixes the kinds of building that count: only
apartments in Porto Alegre, so a search for houses would be compared with
apartments (use `source: listings` there).

**L62. Some rules of the sales reference are fixed in code.** Only transfers of
at least 99 % of the property count, a price per m² more than 5 times above or
below the neighborhood's median is dropped, and the files are downloaded again
after 30 days.

**L61. The minimum discount does not vary with the bedrooms.** The filter has
one minimum, and a lower one with parking.

**L38. Score curves are fixed in code.** Weights are configurable; the shapes
are not: budget points fall from 75 % to 100 % of the budget, price per m² from
80 % to 120 % of the reference (100 % for purchases), access from the limit to
3× the limit or, by a direct line, from 15 to 45 minutes.

## Spreadsheet (`src/househunter/sheet.py`, `xlsx.py`, `table.py`)

**L39. The `.xlsx` file holds values only.** House Hunter refuses to rewrite a
file with formulas, merged cells, validation, conditional formatting, charts or
comments (it would lose them), so such notes belong in the Google Sheet or in
another file. Cell formatting (fonts, colors, date formats) is not kept: dates
come back as numbers. Every previous version is kept as
`<name>.<date-time>.xlsx`; delete old ones by hand.

**L41. Edits to House Hunter's columns during a run are overwritten.** The tab
is read, then House Hunter's columns are written; a change made in between to
one of those columns is replaced. Your own columns are never written.

**L42. New properties are appended at the end**; the rank is a column. Sort by
it in the spreadsheet.

**L44. IDs are matched exactly.** An ID retyped by hand (another case, a
typo) no longer matches its property: the row and its notes stay, and the
property gets a new row. Copy notes over by hand if that happens.

**L43. A renamed House Hunter column becomes yours.** House Hunter then adds
its column again at the end and keeps writing there; the renamed copy keeps its
old values. Changing `output.language` is handled (the columns are renamed).

## Map (`src/househunter/mapcode.py`, `templates/`)

**L45. The map is installed by hand.** The code is pasted into the
spreadsheet's Apps Script project and authorized by its owner; House Hunter
does not deploy it. Generate and paste it again after changing the tab, the
language or the places.

**L46. The map needs the internet.** The page loads Leaflet from unpkg and tiles
from OpenStreetMap (under its tile usage policy, fine for a person's map).
Properties without coordinates are not on the map, only in the sheet.

## Page in the browser (`src/househunter/app.py`, `searchform.py`, `templates/app.*`)

**L67. Saving a search from the page drops the comments of its file.** The file is
written again from its values. Keys the form does not show are kept, and the previous
version, comments included, is copied to `config/backups/`, which is never cleaned. The tier of every
neighborhood no other tier names is written last, the only place where the others count.
*Fix:* a YAML library that keeps comments, one more dependency.

**L68. The form does not show every key.** Pauses, cache, `dedup`, how often pages
are read again, the rules of comparable sales and the output's file, tab and language
are changed in the file. They keep their value when the page saves.
*Fix:* add them to the form as people ask for them.

**L69. Messages of the steps are in English.** The name and progress of each step
are translated, but the text under "Show messages" is what the commands print.
*Fix:* message keys instead of sentences in every step.

**L70. Stopping a run drops the site being collected.** What each earlier step
finished stays, but the listings of the site in progress are not recorded, so that
none is marked offline by mistake. A run also lives with the program: closing it
stops the run.
*Fix:* record a stopped collection as partial.

**L71. The flood maps are drawn simplified.** Patches smaller than 2,500 m² are left
out and outlines may be off by about 12 m on the screen. The distances use the full
map.

**L72. The page was not tried with a real screen reader.** Names, states, focus and
announcements were checked in the browser, by keyboard and with axe-core (no
violation), not by listening to NVDA, VoiceOver or Orca.
*Fix:* a session with one of them and a person who uses it.

## Installed program (`src/househunter/desktop.py`, `window.py`, `packaging/`)

**L73. The installer has no digital signature.** Windows warns about it, and an
antivirus may hold it back.
*Fix:* a paid certificate.

**L74. It does not update itself nor say that there is a new version.** A site that
changes stops being read until the person installs a newer file.

**L75. The Google Sheet still needs an environment variable** with the path of the
service account key. In the installed program, the `.xlsx` file is the usual way.

**L76. The Linux file needs a 64-bit Intel or AMD computer and glibc 2.35 or newer**
(Ubuntu 22.04, Debian 12, Fedora 36 and later ones). It does not run on Alpine, nor on
ARM.

**L77. The window carries a browser, which is only patched by a new version of the
program.** It opens just the page of House Hunter and the pictures of the map; other sites
open in the person's browser. On a Linux that does not let a program isolate its parts,
such as Ubuntu 24.04, it runs without that isolation.

## Leindecker (`src/househunter/collectors/leindecker.py`)

**L47. Leindecker listings have no coordinates.** Neither the search cards nor
the listing page give them (the address is only the neighborhood), so their
official neighborhood and flood distance stay to confirm, and the
neighborhood tier is unknown. The sheet shows the neighborhood the site states
in its own column, "Neighborhood (listing)": it is not checked, and it counts
neither in the score nor in the filters.

**L48. Leindecker cards are read from rendered page elements**, which change
more easily than data: a layout change shows up as partial runs with the
reason (no card and no total on the first page). The site's coordinates are
not published, see L47. Its pages also overlap (the order shifts while a run
reads them: a listing can show on two pages and another on none), so a run
can read fewer listings than the total and stay partial. Searches limited to
neighborhoods (`only_listed`) are shorter and suffer less from it.

## Foxter (`src/househunter/collectors/foxter.py`)

**L64. More than 24 homes alike in neighborhood, area and price are not all
read.** The site shows 24 results per search and the rest come from an address
`robots.txt` disallows, so the search is split by those three until nothing is
left to split by. Homes above 1,000 m², where the site's area filter ends, may
also be missed in a split search. The run is then recorded as partial, and
nothing is marked as gone. A wide search takes hundreds of requests: when
`http.max_requests_per_site` is lower than that, the run stops there, partial.

**L65. The page has two map points.** They are hundreds of meters apart. The
collector uses the one that matches another site's listings at the same street
number: of 84 addresses compared on 2026-12-28, 81 were within 90 m (median 5 m)
and 3 about 1 km apart. Which site is wrong in such a case is not detected.

## Jetimob platform (`src/househunter/collectors/jetimob.py`)

**L50. A Jetimob search shows at most 64 results** (8 pages of 8), and its
address has no price, type or bedroom filter (a type in the path is ignored).
The rest of the city's rentals come from the site's sitemap, known by their
address alone (type and bedrooms): their price, fees, area and map point are
known only once the read step reads their pages, which it does for every one
that the address does not rule out.

**L51. A removed Jetimob listing is not recognized as removed.** How the
platform answers for one is not known yet, so reading its page fails, and the
listing is marked gone only when the search stops showing it.

**L52. An approximate map point is dropped only after the listing page is
read.** The platform marks it on the listing page; until then the search
result's point is used for the neighborhood and the flood distance. That
point alone never keeps a listing from being read.

**L53. The platform's furnished field is not read**, since what its codes mean
is not documented; the listing text still says it.

## Assisted import (`src/househunter/importer.py`)

**L54. An imported listing is never marked gone.** Saved pages say nothing
about the listings that were not saved, so an import run is never complete.
Import a page again to update it; a listing taken down stays in the sheet
until you mark it there.

**L55. Only what a saved page states for search engines is read** (schema.org
data and meta tags), not its layout. A site whose pages carry little of it
gives little: often no condominium fee or property tax (to confirm), and no
neighborhood but the one the map point gives. A page saved without its
address (canonical link, og:url or the browser's "saved from" note) is
skipped.

**L56. A page that also describes other listings loses what they disagree
on.** Some listing pages carry "similar listings" in their schema.org data.
A value stated differently by two of them (bedrooms, price...) cannot be
told apart and stays to confirm, and so does a value only one of several
listed homes states; the agency's own data (seller, publisher) is never read
as the listing's. Such a page may lose most of its values: its own
description in the page's meta tags is still read. The other way round, a
related listing that states nothing in conflict (no price, no rooms of its
own) cannot be told from a second block about the same listing, and may
lend it its title or text. Area in a unit other than square meters is left
to confirm, not converted.

## Review gate (`.claude/skills/commit-review/`)

**L9. The gate has no automated tests.** It was checked by hand against scratch
repositories.
*Fix:* a test that builds a scratch repository with known good and bad commits
and runs the script.

**L10. Commit messages only.** The attribution check reads commit messages; pull
request descriptions are read by eye.

**L11. Platform requirements.** The script needs bash 4 or newer (macOS ships
3.2) and expects `.venv/bin/python`; on Windows set `HH_PYTHON` to the venv's
`Scripts/python.exe`.

## Continuous integration

**L12. GitHub Actions are pinned by tag, not by commit hash.** A moved tag would
change what runs.
*Fix:* pin each action to a full commit hash.

**L13. Python 3.11 to 3.13 are tested only in CI.** Local development uses 3.10.
