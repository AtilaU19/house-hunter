"""robots.txt rules as RFC 9309 defines them.

The standard library's ``urllib.robotparser`` is not used: it ignores the
``*`` and ``$`` wildcards and applies the first matching rule instead of the
longest one, so it allows URLs that many real robots.txt files disallow (for
example ``Disallow: /*?*`` after ``Allow: /``).

What is implemented:
- groups: consecutive ``User-agent`` lines followed by their rules; every group
  naming our product token (case-insensitive) is merged, and the ``*`` groups
  are used only when no group names us; no matching group means no rules. Only
  ``Allow``/``Disallow`` lines close a list of user agents, so other records
  (``Crawl-delay``, ``Content-Signal``...) between them never split a group;
- ``Allow`` and ``Disallow`` patterns with ``*`` (any characters) and a final
  ``$`` (end of URL), matched against the path and query of the URL;
- percent-encoding as section 2.2.2 asks: an escaped unreserved character is
  decoded, an escaped reserved one stays escaped (so ``%2F`` is not ``/`` and
  ``%24`` is a literal ``$``, not an anchor), other characters are escaped;
- the longest matching pattern wins, and ``Allow`` wins a tie;
- an empty ``Disallow`` adds no rule, and ``/robots.txt`` itself is always
  allowed;
- ``Crawl-delay`` (not part of RFC 9309, but a clear request to slow down) from
  the selected groups; the largest value is kept.

Matching uses plain string search, never regular expressions, so a pattern
with many wildcards cannot make it slow.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
# Characters kept literally: unreserved, reserved (RFC 3986) and "%" escapes.
_LITERAL = _UNRESERVED | frozenset(":/?#[]@!$&'()*+,;=")
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
_TOKEN = re.compile(r"[A-Za-z_-]+")
_KEYS = frozenset({"user-agent", "allow", "disallow", "crawl-delay"})


def decode_robots(body: bytes) -> str:
    """robots.txt is UTF-8 (RFC 9309); a file in another encoding is read as
    Latin-1 so its rules keep their bytes instead of turning into "?"."""
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        text = body.decode("latin-1")
    return text.lstrip("\ufeff")


def normalize(text: str) -> str:
    """Percent-encoding that compares equal for equal URLs (RFC 9309 2.2.2)."""
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        match = _ESCAPE.match(text, i) if ch == "%" else None
        if match:
            decoded = chr(int(match.group(1), 16))
            out.append(decoded if decoded in _UNRESERVED else "%" + match.group(1).upper())
            i += 3
            continue
        if ch in _LITERAL or ch == "%":
            out.append(ch)
        else:
            out.extend(f"%{byte:02X}" for byte in ch.encode("utf-8"))
        i += 1
    return "".join(out)


@dataclass(frozen=True)
class _Rule:
    allow: bool
    pattern: str  # normalized, as written (length decides the longest match)
    parts: tuple[str, ...]  # literal pieces between "*"
    anchored: bool  # ends with "$"

    @classmethod
    def make(cls, allow: bool, value: str) -> _Rule:
        pattern = normalize(value)
        anchored = pattern.endswith("$")
        body = pattern[:-1] if anchored else pattern
        return cls(allow, pattern, tuple(body.split("*")), anchored)

    def matches(self, target: str) -> bool:
        first, *rest = self.parts
        if not target.startswith(first):
            return False
        pos = len(first)
        if not rest:
            return not self.anchored or pos == len(target)
        *middle, last = rest
        for piece in middle:
            found = target.find(piece, pos)
            if found < 0:
                return False
            pos = found + len(piece)
        if self.anchored:
            # The last piece must end the target without overlapping the rest.
            return target.endswith(last) and len(target) - len(last) >= pos
        return target.find(last, pos) >= 0


@dataclass
class RobotsRules:
    rules: list[_Rule] = field(default_factory=list)
    crawl_delay: float = 0.0
    disallow_everything: bool = False

    @classmethod
    def allow_all(cls) -> RobotsRules:
        return cls()

    @classmethod
    def disallow_all(cls) -> RobotsRules:
        return cls(disallow_everything=True)

    @classmethod
    def parse(cls, text: str, user_agent: str) -> RobotsRules:
        token = user_agent.strip().lower()
        groups: list[tuple[list[str], list[_Rule], list[float]]] = []
        agents: list[str] = []
        rules: list[_Rule] = []
        delays: list[float] = []
        in_rules = False

        def close() -> None:
            if agents:
                groups.append((agents, rules, delays))

        for raw_line in text.lstrip("\ufeff").splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if ":" in line:
                key, value = (part.strip() for part in line.split(":", 1))
            elif len(line.split(None, 1)) == 2 and line.split(None, 1)[0].lower() in _KEYS:
                key, value = line.split(None, 1)  # "Disallow /x": a typo, still a rule
            else:
                continue
            key = key.lower()
            if key == "user-agent":
                if in_rules:
                    close()
                    agents, rules, delays = [], [], []
                    in_rules = False
                # "HouseHunter/1.0" names the product token "HouseHunter".
                name = _TOKEN.match(value)
                agents.append(
                    "*" if value.startswith("*") else (name.group(0).lower() if name else "")
                )
            elif not agents:
                continue  # records before the first group (Sitemap, comments)
            elif key in ("allow", "disallow"):
                in_rules = True
                if value:  # "Disallow:" with no path means no rule
                    rules.append(_Rule.make(key == "allow", value))
            elif key == "crawl-delay":
                try:
                    delay = float(value)
                except ValueError:
                    continue
                if math.isfinite(delay) and delay > 0:
                    delays.append(delay)
        close()

        named = [g for g in groups if token in g[0]]
        chosen = named or [g for g in groups if "*" in g[0]]
        merged = cls()
        for _, group_rules, group_delays in chosen:
            merged.rules.extend(group_rules)
            if group_delays:
                merged.crawl_delay = max(merged.crawl_delay, *group_delays)
        return merged

    def can_fetch(self, url: str) -> bool:
        without_fragment = url.split("#", 1)[0]
        parts = urlsplit(without_fragment)
        target = normalize(parts.path or "/")
        if "?" in without_fragment[len(parts.scheme) + 3 :]:
            target += "?" + normalize(parts.query)  # "?" kept even when empty
        if target == "/robots.txt":
            return True
        if self.disallow_everything:
            return False
        best: _Rule | None = None
        for rule in self.rules:
            if not rule.matches(target):
                continue
            if (
                best is None
                or len(rule.pattern) > len(best.pattern)
                or (len(rule.pattern) == len(best.pattern) and rule.allow)
            ):
                best = rule
        return best is None or best.allow
