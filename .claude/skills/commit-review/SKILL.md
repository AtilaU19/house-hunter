---
name: commit-review
description: >
  Review House Hunter commits before they are pushed to the public repository:
  run the mechanical gate on a clean checkout, check public-repo hygiene
  (secrets, personal data, real listing content), the project invariants (no
  invented data, polite collection, user sheet columns preserved, config not
  code, bilingual docs), correctness and tests, then a skeptical pass by
  context-free agents whose objections are verified at the source. Produces a
  ranked report with a push verdict. Use when asked to review a commit, a range,
  unpushed work or a pull request of this repository, or before any push.
---

# Commit review

Adapted from two review workflows: a phased reviewer with a ranked report and a
ship gate, and a skeptical challenge by independent agents. The goal is to find
what is wrong before it becomes public, not to approve.

Prefer running the whole workflow in a **delegated subagent** when the main
conversation already carries other work: a fresh context follows every phase,
a crowded one skips phases silently.

## Inputs

- **Target**: a commit, a `<base>..<head>` range, or a PR number. Default:
  commits not yet on the upstream branch (`@{upstream}..HEAD`), or the whole
  history when there is no upstream yet.
- For a PR: `gh pr view <n>` and `gh pr diff <n>`; also `gh pr checks <n>`.

Write the report in the language the user writes in.

## Phases

Work in order, keep a running findings list, rank at the end.

### 1. Scope

`git log --format='%h %s' <range>` and `git diff --stat <base> <head>`. Read the
**whole** changed files at the head, not hunks. Classify the span: code
(`src/`), tests, config, docs, CI, skill files. A docs-only or config-only
change still runs phases 2, 3 and 5; mark the rest N/A with the reason.

### 2. Mechanical gate

```bash
.claude/skills/commit-review/scripts/check-commit.sh [<target>]
```

It builds the head in a throwaway worktree (uncommitted files cannot affect the
result) and runs ruff, format check, pytest and the example-config validation,
then scans the files changed by **every commit** of the range for secrets,
personal data, Google Sheet URLs, local paths and e-mails (a secret added and
later removed is still caught), checks forbidden tracked paths, author
e-mails, and that no commit message carries a `Co-Authored-By` trailer or a
tool attribution line. It needs bash 4+ (on macOS, a newer bash than the system one). Personal
terms that must never be published go in `.git/info/review-denylist`, one regex
per line: that file is local and never committed. Every FAIL is a finding; a
scan hit is reported as file:line and pattern only, never its value.

### 3. Public-repository hygiene

The script cannot recognize a real address, a real person's name, a listing
copied into a fixture or a description of the user's private search. Read new
fixtures, examples, docs and commit messages for that. Follow
`references/invariants.md` §1, including what to do when a secret is found.

### 4. Project invariants

Check every applicable rule in `references/invariants.md` §2–§9: no invented
data, polite collection, user columns preserved, configuration instead of code,
configuration parity, bilingual documentation parity, data licenses, steps that
run on their own. State which rules applied and which did not.

### 5. Correctness and tests

Read the logic line by line. Typical traps here: `None` versus `0`, units
(R$ versus R$/m², meters versus kilometers), inclusive versus exclusive
thresholds, accents and case in neighborhood and street names, coordinates in
(lat, lon) versus (lon, lat), money parsed from Brazilian formats ("1.234,56"),
dates and time zones. Check the tests exercise the change, including the
failure paths; name the 1–3 missing tests that matter.

### 6. Skeptical pass

For any commit that changes behavior in `src/` or the skill scripts, launch
3–5 agents **in parallel, in one batch**, each with the `haiku` model, no
conversation context and read-only instructions. Skip with a stated reason for
docs-only, config-only or trivial changes.

Give each agent a **minimal dossier**: what the code must do and the rules it
must not break (from `references/invariants.md`), the diff (`git show` or
`git diff`), the paths of the full changed files, how the code is called, and
the literal test output. Do **not** include the author's reasoning, value words
("robust", "simple"), earlier review conclusions or the expected verdict.

Roles (pick 3–5):
1. **Correctness**: does the code do what the spec says, line by line?
2. **Edge cases and failures**: empty, missing or malformed input; network
   errors, blocks and timeouts; partial state between steps.
3. **Invariants**: invented data, impolite collection, user columns, hardcoded
   criteria, personal data in code or fixtures.
4. **Tests**: which real case would escape the tests; the missing tests.
5. **Environment**: Python versions 3.10+, dependencies, paths, shell quoting
   in scripts.

Prompt each agent:

```
You are an independent, skeptical reviewer. Role: <ROLE>.
You do not know who wrote this change or why. Do not assume it is correct.
Read-only: do not edit files, commit, push or run anything that changes state.
You may read the listed files and run read-only commands and the test suite.
Cite file:line or the literal snippet for every claim; if unsure of a line, say so.

DOSSIER
<dossier>

Answer with: 1) verdict CORRECT / WITH CAVEATS / DEFECTIVE and confidence;
2) up to 5 concrete objections, each with problem, evidence, impact and an
input that triggers it; 3) what would change your mind; 4) what you could not
assess. Be specific; no praise; no summary of the dossier.
```

Then **verify every objection yourself** at the source (read the lines;
reproduce edge cases in a temporary directory, never in the repository).
Classify each as **CONFIRMED** (becomes a finding), **REFUTED** (cite the
evidence) or **OPEN** (name the test or data needed). Objections raised by two
or more agents independently go first. Small models invent line numbers: an
unverified objection never becomes a finding.

### 7. Report

Severity: **BLOCKER** (must not be pushed: secret, personal data, failing gate,
broken invariant §1), **HIGH** (wrong result or broken invariant), **MEDIUM**,
**LOW**, **NIT**.

Report, most severe first:
- verdict: `READY TO PUSH`, `READY AFTER FIXES` or `DO NOT PUSH`;
- findings as `F<n> · <SEVERITY> · file:line · problem · suggested fix`;
- the gate result line by line (stated even when clean);
- the skeptical-pass score and the CONFIRMED / REFUTED / OPEN table;
- every phase that did not run, as `phase <n>: N/A — <reason>`.

Before sending: re-open every `file:line` cited and confirm it points at the
code described; every "checked and clean" statement names what was checked and
what was outside its scope. Do not fix anything or push without the user's
approval; offer the fixes instead.

## Resources

| File | When |
|---|---|
| `scripts/check-commit.sh` | Phase 2, always |
| `references/invariants.md` | Phases 3 and 4, and to build the skeptics' dossier |
