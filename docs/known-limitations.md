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

**L15. The page cache keeps raw pages on disk.** Search result pages are never
cached, but listing pages (read from stage 3) will be, and they can carry the
names and contacts of the agency and agent. The cache stays in `data_dir`, which
git ignores, and expired files are not deleted.
*Fix:* do not cache listing pages either, or delete cache files older than
`cache_hours` at the start of every run.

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

**L16. Rent searches only.** The search URLs for purchases were not verified, so
a `buy` search ends as a partial run with that reason instead of guessing.
*Fix:* check each site's purchase search pages and add them.

**L17. Guarida splits by whole reais.** A rent with cents, or more than 15
listings at the same price, cannot be separated, and the run is partial.
*Fix:* split by a second filter (bedrooms or neighborhood) when prices tie.

**L18. Auxiliadora reads at most 100 pages**, and when only the JSON-LD is
available the site's total is unknown, so such a run is always partial.

**L19. Site filters are supersets.** Sites filter by rent, not by the monthly
total, and a search with several property types asks for all types. The
configuration's filters are applied by a later step, not by the collector.

**L20. Layouts change without notice.** The collectors were checked against the
real pages on 2026-12-24 (saved locally, never committed); tests use invented
pages with the same structure. A layout change shows up as partial runs with the
reason in `house-hunter status`, not as wrong data.

**L21. A fee printed as 0 is "to confirm".** This also hides a true zero (no
condominium, for example) until someone confirms it.

**L22. Every run reads the search pages again.** They are never cached, so a
second `collect` on the same day repeats the requests. This is on purpose:
results change, and raw pages hold contacts.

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

## Open questions

**L14. Sites listed for the example region but not yet checked.** Whether
QuintoAndar, Leindecker and Lopes allow automated access is checked
(robots.txt and terms of use) before their collectors are written. Chaves na
Mão was checked and removed: its terms of use forbid automated collection. Its
robots.txt allows an `/api/mcp` endpoint for agents; whether its terms allow
using it was not studied.
