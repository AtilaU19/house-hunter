from __future__ import annotations

import pytest

from househunter.robots import RobotsRules, decode_robots

UA = "HouseHunter"

# Shapes taken from real robots.txt files, with invented paths.
ALLOW_THEN_DISALLOW = """
User-Agent: *
Allow: /
Disallow: /api/
Disallow: *.json
Disallow: /*?utm_*

User-Agent: SomeOtherBot
Disallow: /
"""

NO_QUERY_STRINGS = """
# Sitemaps
Sitemap: https://site.test/sitemap.xml

User-agent: *
Content-Signal: search=yes
Allow: /*?relatedAds=true$
Disallow: /*?*
Allow: /api/open
Disallow: /api/
Crawl-delay: 3

User-agent: GPTBot
Content-Signal: ai-train=no
"""


def rules(text: str) -> RobotsRules:
    return RobotsRules.parse(text, UA)


@pytest.mark.parametrize(
    "path, allowed",
    [
        ("/alugar/residencial/cidade?quartos=2&page=2", True),
        ("/api/imoveis", False),
        ("/data/listing.json", False),
        ("/alugar?utm_source=x", False),
        ("/alugar?page=2&utm_source=x", True),  # "/*?utm_*" needs "?utm_"
        ("/", True),
    ],
)
def test_longest_match_beats_an_earlier_allow_all(path, allowed):
    assert rules(ALLOW_THEN_DISALLOW).can_fetch("https://site.test" + path) is allowed


@pytest.mark.parametrize(
    "path, allowed",
    [
        ("/apartamentos/cidade/2-quartos/", True),
        ("/apartamentos/cidade/2-quartos/?pg=2", False),
        ("/apartamentos/?filtro=pmax:2600", False),
        ("/imovel/1/?relatedAds=true", True),  # longer Allow with "$" wins
        ("/imovel/1/?relatedAds=true&x=1", False),  # "$" anchors the end
        ("/api/open", True),
        ("/api/other", False),
        ("/robots.txt", True),
    ],
)
def test_wildcards_and_end_anchor(path, allowed):
    assert rules(NO_QUERY_STRINGS).can_fetch("https://site.test" + path) is allowed


def test_crawl_delay_and_group_choice():
    assert rules(NO_QUERY_STRINGS).crawl_delay == 3
    # A group naming us replaces the "*" groups entirely.
    text = "User-agent: *\nDisallow: /\n\nUser-agent: househunter\nDisallow: /private\n"
    r = rules(text)
    assert r.can_fetch("https://site.test/listing") and not r.can_fetch(
        "https://site.test/private/1"
    )


def test_groups_naming_us_are_merged_and_shared_lines_belong_to_both():
    text = (
        "User-agent: HouseHunter\nUser-agent: OtherBot\nDisallow: /a\n\n"
        "User-agent: HouseHunter\nDisallow: /b\nCrawl-delay: 7\n"
    )
    r = rules(text)
    assert not r.can_fetch("https://site.test/a") and not r.can_fetch("https://site.test/b")
    assert r.crawl_delay == 7


def test_no_matching_group_and_empty_rules_allow_everything():
    assert rules("User-agent: OtherBot\nDisallow: /\n").can_fetch("https://site.test/x")
    assert rules("User-agent: *\nDisallow:\n").can_fetch("https://site.test/x")
    assert rules("").can_fetch("https://site.test/x")


def test_tie_goes_to_allow():
    assert rules("User-agent: *\nDisallow: /page\nAllow: /page\n").can_fetch(
        "https://site.test/page"
    )


def test_comments_are_ignored():
    # Without comment handling the group would not name "*" and the rule
    # would read "/private#no", allowing everything.
    text = "User-agent: *  # everyone\nDisallow: /private# no robots here\n"
    assert not rules(text).can_fetch("https://site.test/private/1")


def test_percent_encoding_is_compared_consistently():
    text = "User-agent: *\nDisallow: /imóveis/\n"
    r = rules(text)
    assert not r.can_fetch("https://site.test/im%C3%B3veis/1")
    assert not r.can_fetch("https://site.test/imóveis/1")


def test_bad_crawl_delay_is_ignored():
    for value in ("abc", "-1", "inf", "nan"):
        assert rules(f"User-agent: *\nCrawl-delay: {value}\n").crawl_delay == 0


def test_disallow_all_still_allows_robots_txt():
    r = RobotsRules.disallow_all()
    assert not r.can_fetch("https://site.test/x") and r.can_fetch("https://site.test/robots.txt")


# -- regressions from the review of the RFC 9309 parser -------------------------


def test_byte_order_mark_does_not_drop_the_first_group():
    for body in (
        b"\xef\xbb\xbfUser-agent: *\nDisallow: /private/\n",
        b"\xef\xbb\xbfUser-agent: *\r\nDisallow: /private/\r\n",
    ):
        assert not rules(decode_robots(body)).can_fetch("https://site.test/private/1")


def test_latin1_file_keeps_its_rules():
    body = "User-agent: *\nDisallow: /imóveis/\n".encode("latin-1")
    r = rules(decode_robots(body))
    assert not r.can_fetch("https://site.test/imóveis/1")
    assert not r.can_fetch("https://site.test/im%C3%B3veis/1")


def test_empty_query_still_has_a_question_mark():
    r = rules("User-agent: *\nDisallow: /*?\n")
    assert not r.can_fetch("https://site.test/list?")
    assert r.can_fetch("https://site.test/list")


@pytest.mark.parametrize(
    "robots, path, allowed",
    [
        # an escaped reserved character is not the character itself
        ("Disallow: /a%2Fb\nAllow: /a/b", "/a%2Fb", False),
        ("Disallow: /a%2Fb\nAllow: /a/b", "/a/b", True),
        ("Disallow: /a%3Fb\nAllow: /a?b", "/a%3Fb", False),
        # %24 and %2A are a literal "$" and "*", not an anchor or a wildcard
        ("Disallow: /file%24", "/file%24x", False),
        ("Disallow: /file%24", "/file", True),
        ("Disallow: /a%2Ab", "/a%2Ab", False),
        ("Disallow: /a%2Ab", "/axb", True),
        # an escaped unreserved character is the character itself
        ("Disallow: /%7Euser", "/~user/page", False),
        ("Disallow: /~user", "/%7euser/page", False),
    ],
)
def test_percent_encoding_follows_rfc_9309(robots, path, allowed):
    assert rules("User-agent: *\n" + robots + "\n").can_fetch("https://site.test" + path) is allowed


def test_largest_crawl_delay_of_the_chosen_groups_only():
    text = (
        "User-agent: househunter\nCrawl-delay: 4\nDisallow: /a\n\n"
        "User-agent: househunter\nCrawl-delay: 9\nDisallow: /b\n\n"
        "User-agent: *\nCrawl-delay: 60\n"
    )
    assert rules(text).crawl_delay == 9


def test_robots_txt_is_allowed_even_under_disallow_everything_rules():
    assert rules("User-agent: *\nDisallow: /\n").can_fetch("https://site.test/robots.txt")


def test_versioned_user_agent_line_names_us():
    r = rules("User-agent: HouseHunter/1.0\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    assert not r.can_fetch("https://site.test/x")


def test_records_between_user_agents_do_not_split_the_group():
    text = "User-agent: OtherBot\nCrawl-delay: 5\nUser-agent: HouseHunter\nDisallow: /x\n"
    r = rules(text)
    assert not r.can_fetch("https://site.test/x") and r.crawl_delay == 5


def test_rules_before_any_user_agent_are_ignored():
    assert rules("Disallow: /\nUser-agent: *\nDisallow: /a\n").can_fetch("https://site.test/b")


def test_many_wildcards_stay_fast():
    import time

    r = rules("User-agent: *\nDisallow: /" + "*a" * 40 + "b\n")
    start = time.perf_counter()
    assert r.can_fetch("https://site.test/" + "a" * 5000)
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize(
    "pattern, path, expected",
    [
        ("/a*b*c$", "/axbyc", True),
        ("/a*b*c$", "/axbycz", False),
        ("/a*c$", "/ac", True),
        ("/a*bc$", "/abc", True),
        ("/ab*b$", "/ab", False),  # pieces may not overlap
        ("/a**b", "/ab", True),
        ("*.json$", "/x.json", True),
        ("*.json$", "/x.jsonp", False),
    ],
)
def test_wildcard_matching(pattern, path, expected):
    allowed = rules(f"User-agent: *\nDisallow: {pattern}\n").can_fetch("https://site.test" + path)
    assert allowed is (not expected)


def test_missing_colon_is_still_a_rule():
    r = rules("User-agent: *\nDisallow /private/\n")
    assert not r.can_fetch("https://site.test/private/1")
    assert r.can_fetch("https://site.test/public")
