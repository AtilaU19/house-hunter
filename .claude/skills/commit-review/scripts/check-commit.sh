#!/usr/bin/env bash
# Mechanical gate for a commit or range of House Hunter commits.
#
# Runs lint, format check, tests and the example-config validation on a clean
# checkout of the target commit (a throwaway git worktree, so uncommitted files
# never leak into the result), then scans the commit for secrets, personal data
# and forbidden paths, and checks author e-mails and commit-message trailers
# (the repository is public).
#
# Usage: check-commit.sh [<commit> | <base>..<head>]
#   default: commits not yet on the upstream branch; without an upstream, the
#   whole history (nothing has been published yet).
# Env:
#   HH_PYTHON          Python with ruff and pytest (default: <repo>/.venv/bin/python)
#   HH_REVIEW_DENYLIST extra regexes, one per line, for personal terms that must
#                      never be published (default: <repo>/.git/info/review-denylist,
#                      which is local and never committed)
# Exit: 0 when every check passes, 1 otherwise. Matches are reported as
# commit file:line and pattern name only, never the matched text.
# Every commit of the range is scanned, so a secret added in one commit and
# removed in a later one is still caught. Requires bash 4+ and git 2.5+.
set -euo pipefail

REPO="$(git rev-parse --show-toplevel)"
cd "$REPO"
PY="${HH_PYTHON:-$REPO/.venv/bin/python}"
DENYLIST="${HH_REVIEW_DENYLIST:-$(git rev-parse --git-path info/review-denylist)}"
EMPTY_TREE="$(git hash-object -t tree /dev/null)"

if [[ ! -x "$PY" ]]; then
  echo "Error: no Python at $PY (set HH_PYTHON)" >&2
  exit 1
fi

target="${1:-}"
whole_history=0
if [[ -z "$target" ]]; then
  if upstream="$(git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2>/dev/null)"; then
    target="$upstream..HEAD"
  else
    target="HEAD"; whole_history=1 # nothing published yet: check every commit
  fi
fi
if ((whole_history)); then
  head="$(git rev-parse --verify "HEAD^{commit}")"; base="$EMPTY_TREE"; log_range="$head"
elif [[ "$target" == *..* ]]; then
  base="$(git rev-parse --verify "${target%%..*}^{commit}")"
  head="$(git rev-parse --verify "${target##*..}^{commit}")"
  log_range="$base..$head"
else
  head="$(git rev-parse --verify "$target^{commit}")"
  if base="$(git rev-parse --verify --quiet "$head^")"; then log_range="$base..$head"; else
    base="$EMPTY_TREE"; log_range="$head"
  fi
fi
if [[ -z "$(git rev-list "$log_range")" ]]; then
  echo "Nothing to check: $target has no commits."
  exit 0
fi

failures=0
pass() { printf 'PASS  %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; failures=$((failures + 1)); }

echo "Target: $(git rev-parse --short "$head") ($(git rev-list --count "$log_range") commit(s): $target)"

# --- clean checkout of the head commit -------------------------------------
tmp="$(mktemp -d)"
cleanup() { git worktree remove --force "$tmp/wt" >/dev/null 2>&1 || true; rm -rf "$tmp"; }
trap cleanup EXIT
git worktree add --quiet --detach "$tmp/wt" "$head"

run() { # name, command...
  local name="$1"; shift
  if (cd "$tmp/wt" && PYTHONPATH="$tmp/wt/src" "$@") >"$tmp/out" 2>&1; then pass "$name"
  else fail "$name"; tail -n 25 "$tmp/out" | sed 's/^/      /'; fi
}
if ! origin="$(cd "$tmp/wt" && PYTHONPATH="$tmp/wt/src" "$PY" -c 'import househunter; print(househunter.__file__)' 2>&1)"; then
  fail "package does not import from the clean checkout: $origin"
elif [[ "$origin" == "$tmp/wt/"* ]]; then pass "package imported from the clean checkout"
else fail "package imported from $origin instead of the clean checkout"; fi
run "ruff check" "$PY" -m ruff check --no-cache .
run "ruff format --check" "$PY" -m ruff format --check --no-cache .
run "pytest" "$PY" -m pytest -q -p no:cacheprovider
run "example config validates" "$PY" -m househunter --config config/example.yaml check-config

# --- forbidden paths tracked at the head -----------------------------------
forbidden="$(git ls-tree -r --name-only "$head" | grep -E \
  '^config/(local|backups/)|^data/|(^|/)\.env$|(^|/)\.env\.(local|prod|production|dev|development)$|(^|/)secrets/|service-account.*\.json$|credentials.*\.json$|\.(pem|key)$' || true)"
if [[ -z "$forbidden" ]]; then pass "no forbidden paths tracked"
else fail "forbidden paths tracked:"; sed 's/^/      /' <<<"$forbidden"; fi

# --- content scan, commit by commit ----------------------------------------
declare -A patterns=(
  [private-key]='-----BEGIN [A-Z ]*PRIVATE KEY-----'
  [google-service-account]='"private_key(_id)?"[[:space:]]*:'
  [github-token]='gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}'
  [aws-key]='AKIA[0-9A-Z]{16}'
  [generic-secret]='(api[_-]?key|secret|token|passw(or)?d)[[:space:]]*[:=][[:space:]]*["'"'"'][^"'"'"'[:space:]]{12,}'
  [google-sheet-url]='docs\.google\.com/spreadsheets/d/[A-Za-z0-9_-]{20,}'
  [local-home-path]='/(home|Users)/[a-z][a-z0-9_-]+/'
  [email]='[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
)
if [[ -f "$DENYLIST" ]]; then
  n=0
  while IFS= read -r re || [[ -n "$re" ]]; do # also reads a last line without newline
    re="${re%$'\r'}"
    [[ -z "$re" || "$re" == \#* ]] && continue
    n=$((n + 1)); patterns[denylist-$n]="$re"
  done <"$DENYLIST"
fi
if ! git rev-list --reverse "$log_range" >"$tmp/commits"; then
  echo "Error: cannot list the commits of $target" >&2; exit 1
fi
hits=""; scanned=0
while IFS= read -r commit; do
  if ! git diff-tree --no-commit-id --name-only -r --root --diff-filter=d "$commit" >"$tmp/files"; then
    echo "Error: cannot list the files of $commit" >&2; exit 1
  fi
  mapfile -t files <"$tmp/files"
  ((${#files[@]})) || continue
  scanned=$((scanned + ${#files[@]}))
  short="$(git rev-parse --short "$commit")"
  for name in "${!patterns[@]}"; do
    found="$(git grep -n -I -i -E -e "${patterns[$name]}" "$commit" -- "${files[@]}" 2>/dev/null \
      | { if [[ "$name" == email ]]; then
            grep -viE 'users\.noreply\.github\.com|@example\.(com|org|net)|noreply@' || true
          else cat; fi; } \
      | cut -d: -f2,3 || true)"
    [[ -n "$found" ]] && hits+="$(sed "s/^/      [$name] $short /" <<<"$found")"$'\n'
  done
done <"$tmp/commits"
if [[ -z "$hits" ]]; then
  pass "no secrets or personal data in $scanned file version(s) across the range$([[ -f "$DENYLIST" ]] && echo ' (denylist applied)')"
else
  fail "possible secrets or personal data (values not shown):"; printf '%s' "$(sort -u <<<"$hits")"$'\n'
fi

# --- author and committer e-mails ------------------------------------------
emails="$(git log --format='%ae%n%ce' "$log_range" | sort -u | grep -vE 'users\.noreply\.github\.com$|^noreply@github\.com$' || true)"
if [[ -z "$emails" ]]; then pass "author/committer e-mails are GitHub noreply"
else fail "non-noreply author/committer e-mails (public repository):"; sed 's/^/      /' <<<"$emails"; fi

# --- commit-message attribution ---------------------------------------------
# Commits carry only the maintainer as author: no co-author trailers and no
# tool attribution lines. Matched only at the start of a line (trailer form),
# so prose that quotes the rule does not count. git, not awk, does the
# matching, and a git failure is a FAIL, never a silent pass.
if attrib="$(git log -i -E --format='%h %s' \
    --grep='^[[:space:]]*co-authored-by:' \
    --grep='^[^[:alnum:]]*generated (with|by) \[?claude( code)?\]?' \
    "$log_range")"; then
  if [[ -z "$attrib" ]]; then pass "no co-author or tool attribution in commit messages"
  else fail "commit messages with co-author or tool attribution:"; sed 's/^/      /' <<<"$attrib"; fi
else
  fail "could not read commit messages for the attribution check"
fi

echo
if ((failures)); then echo "Result: $failures check(s) failed"; exit 1; fi
echo "Result: all checks passed"
