# House Hunter invariants

Rules a commit must not break. Each has what to look for and how to check it.
A violation is at least HIGH; one that would publish a secret or personal data
is a BLOCKER.

## 1. Public-repository hygiene

The repository is public. Nothing personal or secret is ever committed.

- No credentials: keys, tokens, passwords, service-account JSON. Keys live in a
  password manager and reach the code through the env var named in
  `output.credentials_env`.
- No personal configuration: `config/local.yaml`, real spreadsheet ids or URLs,
  the user's real addresses, workplaces or neighborhood preferences. The
  example config stays fictitious, and a test enforces `google_sheet_id: null`.
- No collected data: listing HTML, listing text, photos, outputs, `data/`.
- Test fixtures are **synthetic**: they reproduce a site's structure with
  invented values. A fixture copied from a real page (real broker names,
  phones, addresses, listing ids) is a finding.
- No local paths (`/home/<user>/...`) or machine-specific settings.
- Author e-mails are GitHub `noreply`.
- Commits name only the maintainer: no `Co-Authored-By` trailers and no tool
  attribution lines ("Generated with ...") in commit messages or PR descriptions.
  The script checks commit messages (lines starting with those forms); read PR
  descriptions by eye.

Check: `scripts/check-commit.sh` covers patterns and paths; read new fixtures
and docs by eye, because a real address or name has no pattern.

If a secret is found: do not repeat its value anywhere, stop the push, say it
must be revoked/rotated, and rewrite the unpushed commits. If it was already
pushed, say so explicitly: rotation is mandatory, history rewriting is not
enough.

## 2. No invented data

Whatever a listing does not state is `None` in the data model and `N/I` /
`To confirm` in outputs. Never a default that looks like a fact.

Look for: `or 0`, `.get(x, 0)`, `or ''` on listing fields; a missing condo fee,
tax, area or bedroom count turned into a number; a neighborhood copied from the
listing when the official one could not be computed; text features defaulting
to "Yes"/"No" instead of "N/I". Missing must stay distinguishable from zero in
totals, scores and the sheet.

## 3. Polite collection

- One request at a time per site, pause `http.delay_seconds` (minimum 2 s)
  between requests, per-run cap `http.max_requests_per_site`, cache reused.
- `robots.txt` respected; honest User-Agent naming the project (no browser
  impersonation).
- Stop the site at the first HTTP 403/429, CAPTCHA or verification page. Never
  retry around it, rotate identities, use proxies or headless tricks.
- Sites that refuse automated access are not added.

Look for: thread pools or `asyncio.gather` over one host, retry loops on
403/429, a hardcoded browser User-Agent, requests that bypass the shared HTTP
client.

## 4. The user's columns are never overwritten

Sheet updates touch only the columns House Hunter manages, matching rows by the
stable property id. Columns such as Status, Visit notes and any column the user
adds are preserved, including when rows are reordered, added or removed.

Look for: clearing a range or rewriting the whole sheet, matching rows by
position, deleting rows of properties that went offline instead of marking
them.

## 5. Configuration, not code

Criteria, thresholds, neighborhoods, places, score weights and region data come
from `config/`. The old one-off scripts hid per-property fixes inside the code;
this project must not.

Look for: hardcoded prices, distances, neighborhood names, coordinates, line
numbers, listing ids, or `if id == "..."` special cases in `src/`. A region
specific value belongs in `config/regions/<region>.yaml`.

## 6. Configuration parity

A new or changed configuration key needs, in the same commit: the dataclass and
validation in `config.py`, `config/example.yaml` (commented), a test, and the
README in **both** languages when users must know about it.

## 7. Bilingual documentation parity

`README.md` and `README.pt-BR.md`, every `docs/<name>.md` and its
`docs/<name>.pt-BR.md` (and `CONTRIBUTING.md`, `SECURITY.md`, which are
bilingual in one file) state the same facts. A change to one side without
the other is a finding, unless it is a translation fix.

## 8. Data licenses and attribution

Third-party data (OpenStreetMap ODbL, UFRGS/IPH CC BY 4.0, city open data) is
downloaded at run time, never committed, and credited in the README and in the
region's `attribution`. A new data source needs both.

## 9. Each step runs on its own

Steps share state through the local database and the data model, not through
in-memory globals or ad hoc JSON files. A step must be runnable alone on the
stored state of the previous one.
