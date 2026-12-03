"""Regression tests for bench_wild_literals.py, one per defect found in it
while it was written. Each was a wrong count before it was a test.

Credential-shaped values are assembled at run time: the repository scans its
own pushes for secrets, and a literal here would be reported as one."""
import json
import random
import re
import string
from collections import defaultdict

import bench_wild_literals as wl
import pytest

rng = random.Random(7)


def _alnum(n, alphabet=string.ascii_letters + string.digits):
    return "".join(rng.choice(alphabet) for _ in range(n))


GHP = "ghp" + "_" + _alnum(36)
AKIA = "AK" + "IA" + _alnum(16, string.ascii_uppercase + string.digits)

ANCHORS = [
    {"id": "GL:github-pat", "provider": "github", "prefixes": ["ghp_"],
     "search": re.compile(r"(?<![A-Za-z0-9_])(ghp_[0-9a-zA-Z]{36})", re.ASCII)},
    {"id": "TH:Github", "provider": "github", "prefixes": ["ghp_"],
     "search": re.compile(r"(?<![A-Za-z0-9_])(ghp_[0-9a-zA-Z]{36,40})", re.ASCII)},
    {"id": "GL:aws-access-token", "provider": "aws", "prefixes": ["AKIA"],
     "search": re.compile(r"(?<![A-Za-z0-9_])(AKIA[0-9A-Z]{16})", re.ASCII)},
]


def _occ(line):
    by_prefix = defaultdict(list)
    for a in ANCHORS:
        for p in a["prefixes"]:
            by_prefix[p].append(a)
    prefix_re = re.compile("|".join(re.escape(p) for p in sorted(by_prefix, key=len, reverse=True)))
    return wl.line_occurrences(line, by_prefix, prefix_re, {a["id"]: a["provider"] for a in ANCHORS})


class TestJsonLines:
    def test_a_unicode_line_separator_inside_a_record_does_not_split_it(self):
        """splitlines() broke a Nosey Parker record holding U+2028 in two (a
        crash) and dropped TruffleHog and Kingfisher records the same way (a
        finding lost, scored as a miss)."""
        text = json.dumps({"snippet": "a b\x0cc"}, ensure_ascii=False) + "\n" + json.dumps({"n": 1}) + "\n"
        records = [json.loads(line) for line in wl._jsonl(text) if line.strip()]
        assert records == [{"snippet": "a b\x0cc"}, {"n": 1}]


class TestScratch:
    def test_reports_go_somewhere_that_exists_whoever_calls(self, monkeypatch, tmp_path):
        """Runners wrote under WILD_ROOT/scans, which bench_multitool_current.py
        never creates: Gitleaks could not write its report."""
        monkeypatch.setattr(wl, "WILD", str(tmp_path / "does-not-exist"))
        a, b = wl._scratch(), wl._scratch()
        import os

        assert os.path.isdir(a) and os.path.isdir(b) and a != b and not os.listdir(a)


class TestLineOccurrences:
    def test_the_longest_match_is_the_value_and_every_type_is_listed(self):
        kept, skipped = _occ(f'token = "{GHP}"')
        assert [(v, tids, prov) for _s, v, tids, prov in kept] == [
            (GHP, ["GL:github-pat", "TH:Github"], ["github"])]
        assert not skipped

    def test_a_match_followed_by_a_letter_is_part_of_a_longer_token(self):
        kept, skipped = _occ(f"blob = {AKIA}Q{_alnum(20)}")
        assert kept == [] and skipped["followed_by_alnum"] == 1

    def test_two_literals_of_one_provider_on_a_line_are_ambiguous(self):
        other = "ghp" + "_" + _alnum(36)
        kept, skipped = _occ(f'pair = ["{GHP}", "{other}"]')
        assert kept == [] and skipped["two_literals_one_provider"] == 2

    def test_a_junk_substring_does_not_make_a_real_literal_one_of_two(self):
        """The provider count included matches discarded a moment later as
        the start of a longer token, so a real literal sharing its line with
        one was dropped as ambiguous."""
        junk = "ghp" + "_" + _alnum(36) + "Z" + _alnum(10)  # longer than any ghp_ type
        kept, skipped = _occ(f'real = "{GHP}"; blob = "{junk}"')
        assert [v for _s, v, _t, _p in kept] == [GHP]
        assert skipped["followed_by_alnum"] == 1 and not skipped["two_literals_one_provider"]

    def test_different_providers_on_one_line_are_both_kept(self):
        kept, _ = _occ(f'cfg(aws="{AKIA}", gh="{GHP}")')
        assert sorted(v for _s, v, _t, _p in kept) == sorted([AKIA, GHP])


class TestSuppressionDirectives:
    def test_each_tools_own_spelling(self):
        for line in ('x = "v" // gitleaks:allow', "x = v  # betterleaks:allow",
                     "x = v  # kingfisher:ignore", "x = v  // trufflehog:ignore",
                     "x = v  # pragma: allowlist secret"):
            assert wl._DIRECTIVE.search(line), line

    def test_ordinary_words_are_not_directives(self):
        for line in ("allowlist = []", "# ignore this test", "pragma once"):
            assert not wl._DIRECTIVE.search(line), line


class TestInterventions:
    CANON = 'cfg_value = "{}"'

    def _iv(self, line):
        start = line.index(GHP)
        return wl.interventions(line, start, GHP, self.CANON.format(GHP))

    def test_follow_changes_only_the_character_after_the_value(self):
        line = f"client = Github(auth={GHP}), retries=3"
        follow, lead = self._iv(line)
        assert follow == f"client = Github(auth={GHP} , retries=3"
        assert len(follow) == len(line)
        assert [i for i, (a, b) in enumerate(zip(line, follow, strict=True)) if a != b] == [line.index(GHP) + len(GHP)]

    def test_lead_changes_only_the_text_before_the_value(self):
        follow, lead = self._iv(f"client = Github(auth={GHP}), retries=3")
        assert lead == f'cfg_value = "{GHP}), retries=3'

    def test_a_value_ending_its_line_has_no_follow_variant(self):
        follow, lead = self._iv(f"export GITHUB_TOKEN={GHP}")
        assert follow is None and lead == f'cfg_value = "{GHP}'

    def test_a_multi_byte_following_character_is_one_change(self):
        follow, _ = self._iv(f"token: {GHP}…more")
        assert follow == f"token: {GHP} more"

    def test_a_wrong_offset_is_an_error_not_a_silent_mismatch(self):
        line = f'x = "{GHP}"'
        with pytest.raises(ValueError):
            wl.interventions(line, 0, GHP, self.CANON.format(GHP))


class TestAttribution:
    def test_every_condition_maps_to_its_occurrence(self):
        assert wl._sid_of("/t/control/s0000012.txt") == "s0000012"
        assert wl._sid_of("/t/line/s0000012.txt") == "s0000012"
        assert wl._sid_of("/t/file/s0000012/config.yaml") == "s0000012"
        assert wl._sid_of("/t/file/s0000012/.env") == "s0000012"
        assert wl._sid_of("/t/other/x.txt") is None

    def test_only_a_rule_naming_the_provider_is_a_detection(self):
        o = {"types": ["GL:github-pat"]}
        assert wl.detected(o, "gitleaks", ["github-pat"])
        assert not wl.detected(o, "gitleaks", ["generic-api-key"])
        assert not wl.detected(o, "gitleaks", [])


class TestKeywordOccurrences:
    HEX = "".join(rng.choice("0123456789abcdef") for _ in range(32))
    UUID = "-".join("".join(rng.choice("0123456789abcdef") for _ in range(n)) for n in (8, 4, 4, 4, 12))
    ANCH = [{"id": "GL:heroku-api-key", "provider": "heroku", "kw": re.compile("(?:heroku)", re.I),
             "kw_src": "(?:heroku)", "secret": re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")},
            {"id": "GL:adobe-client-id", "provider": "adobe", "kw": re.compile("(?:adobe)", re.I),
             "kw_src": "(?:adobe)", "secret": re.compile(r"[a-f0-9]{32}")}]

    def test_an_assignment_after_the_keyword_is_kept_with_its_identifier(self):
        for line in (f'HEROKU_API_KEY = "{self.UUID}"', f'"heroku_key": "{self.UUID}",',
                     f"heroku_token: {self.UUID}", f"export HEROKU_API_KEY={self.UUID}"):
            kept, _ = wl.keyword_occurrences(line, self.ANCH)
            assert [(v, t) for _s, v, t, _p, _k in kept] == [(self.UUID, ["GL:heroku-api-key"])], line
            assert kept[0][4].lower().startswith("heroku")

    def test_a_value_not_assigned_to_the_keyword_is_not_taken(self):
        kept, why = wl.keyword_occurrences(f"# heroku docs, commit {self.HEX}", self.ANCH)
        assert kept == []

    def test_a_value_inside_a_longer_token_is_not_taken(self):
        kept, why = wl.keyword_occurrences(f"adobe_id = {self.HEX}ff00", self.ANCH)
        assert kept == [] and why["followed_by_alnum"] == 1

    def test_a_start_already_taken_by_a_prefix_occurrence_is_skipped(self):
        line = f'HEROKU_API_KEY = "{self.UUID}"'
        start = line.index(self.UUID)
        kept, _ = wl.keyword_occurrences(line, self.ANCH, taken={start})
        assert kept == []


class TestKeywordPrefilter:
    """A first full extraction spent hours running 785 keyword patterns on
    every candidate line. Each pattern now runs only on lines holding one of
    its required literals, which may skip work but never a match."""

    @pytest.mark.parametrize("pattern,needs", [
        (r"(?:heroku)", {"heroku"}),
        (r"(?:new-relic|newrelic|new_relic)(?:[ \tA-Za-z0-9_.-]{0,20})[ \t'\"]{0,3}",
         {"-relic", "relic", "_relic"}),     # re's parser factors out "new"
        (r"(?i:[A-Za-z0-9_.-]{0,10}?(?:(?:[Oo]kta|OKTA))(?:[ \tA-Za-z0-9_.-]{0,20}))", {"okta"}),
        (r"(?:ETSY|[Ee]tsy)", {"etsy"}),
        (r"[A-Za-z0-9_]{0,20}", None),       # nothing required
        (r"(?:ab|heroku)", None),            # one branch too short to require
    ])
    def test_required_literals(self, pattern, needs):
        assert wl.required_literals(pattern) == needs

    def test_every_match_holds_a_required_literal(self):
        for pattern in (r"(?:heroku)(?:[ \tA-Za-z0-9_.-]{0,20})", r"(?:ETSY|[Ee]tsy)",
                        r"(?i:[A-Za-z0-9_.-]{0,10}?(?:(?:[Oo]kta|OKTA)))"):
            needs = wl.required_literals(pattern)
            rx = re.compile(pattern, re.I | re.ASCII)
            for line in ("HEROKU_API_KEY = x", "Etsy key", "my_OKTA_token", "OkTa"):
                for m in rx.finditer(line):
                    if m.group(0):
                        assert any(n in m.group(0).lower() for n in needs)

    def test_prefilter_changes_no_result(self):
        anch = [dict(a, kw_needs=wl.required_literals(a["kw_src"]))
                for a in TestKeywordOccurrences.ANCH]
        bare = [dict(a, kw_needs=None) for a in TestKeywordOccurrences.ANCH]
        hx = TestKeywordOccurrences.HEX
        for line in (f'HEROKU_API_KEY = "{hx}"', f"adobe_id: {hx}", f"nothing {hx}",
                     f'"heroku_key": "{hx}", "adobe": "{hx}"'):
            assert wl.keyword_occurrences(line, anch) == wl.keyword_occurrences(line, bare)


class TestIdentifierNamesProvider:
    """A rule's keyword match does not by itself say whose credential follows:
    `box` matches SANDBOX, `line` PIPELINE, and Nosey Parker's Facebook rule
    fires after a bare `key`. A first keyword extraction would have labelled
    any 32-hex value after `api_key` a Facebook credential."""

    @pytest.mark.parametrize("ident,provider,needs,ok", [
        ("BOX_TOKEN", "box", {"box"}, True),
        ("SANDBOX_TOKEN", "box", {"box"}, False),
        ("PIPELINE_SECRET", "linemessaging", {"line"}, False),
        ("LINE_CHANNEL_TOKEN", "linemessaging", {"line"}, True),
        ("twitterKey", "wit", {"wit"}, False),
        ("api_key", "facebook", {"api", "key", "secret"}, False),
        ("FACEBOOK_APP_SECRET", "facebook", {"api", "key", "secret"}, True),
        ("NEW_RELIC_LICENSE_KEY", "newrelic", {"relic", "-relic", "_relic"}, True),
        ("newRelicKey", "newrelic", {"relic"}, True),
        ("SUMO_ACCESS_ID", "sumologic", {"sumo"}, True),
        ("JIRA_API_TOKEN", "atlassian", {"jira", "confluence", "atlassian"}, True),
        ("API_TOKEN", "apilayer", {"apilayer"}, False),
        ("HEROKU_API_KEY", "heroku", {"heroku"}, True),
        ("herokuapp_key", "heroku", {"heroku"}, True),
        ("user_token", "user", {"user"}, False),
        ("session_token", "aws", {"session", "token"}, False),
        ("AWS_SESSION_TOKEN", "aws", {"session", "token"}, True),
    ])
    def test_names_provider(self, ident, provider, needs, ok):
        assert wl.names_provider(ident, provider, needs) is ok

    def test_identifier_from_a_match_that_starts_at_a_quote(self):
        line = 'cfg = {"CLOUDFLARE_API_TOKEN": "x"}'
        start = line.index('"CLOUD')
        assert wl._identifier_at(line, start, start + 22) == "CLOUDFLARE_API_TOKEN"

    def test_keyword_inside_another_word_is_not_kept(self):
        hx = TestKeywordOccurrences.HEX
        anch = [{"id": "TH:box", "provider": "box", "kw": re.compile("(?:box)", re.I),
                 "kw_src": "(?:box)", "kw_needs": {"box"}, "secret": re.compile(r"[0-9a-f]{32}")}]
        kept, why = wl.keyword_occurrences(f'SANDBOX_TOKEN = "{hx}"', anch)
        assert kept == [] and why["identifier_does_not_name_provider"] == 1
        kept, _ = wl.keyword_occurrences(f'BOX_TOKEN = "{hx}"', anch)
        assert [v for _s, v, *_ in kept] == [hx]


class TestKeywordIndex:
    """The per-line gate over all keyword anchors once ran one alternation of
    785 patterns on every line; the index must select exactly the anchors the
    per-anchor literal test selects, and gate exactly where one matches."""

    def test_trie_regex_matches_exactly_its_words(self):
        words = ["new-relic", "newrelic", "new", "relic", "box", "boxer", "a.b"]
        rx = re.compile(wl.trie_regex(words) + r"\Z")
        for w in words:
            assert rx.match(w), w
        for w in ("ne", "newr", "bo", "axb", "boxe", "relics"):
            assert not rx.match(w), w

    def _anchors(self):
        out = []
        for i, kw in enumerate(["(?:heroku)", "(?:new-relic|newrelic|new_relic)",
                                "(?:mailchimp|mc).{0,20}\\b", "(?:box)", "(?:boxer)"]):
            out.append({"id": f"T:{i}", "provider": f"p{i}", "kw": re.compile(kw, re.I | re.ASCII),
                        "kw_src": kw, "kw_needs": wl.required_literals(kw),
                        "secret": re.compile(r"[0-9a-f]{32}")})
        return out

    def test_candidates_equal_the_per_anchor_literal_test(self):
        an = self._anchors()
        idx = wl.KeywordIndex(an)
        for line in ("HEROKU and NEW_RELIC", "boxer box", "mc x", "nothing", "newrelic", "BOXER"):
            low = line.lower()
            want = [a for a in an if not a["kw_needs"] or any(n in low for n in a["kw_needs"])]
            assert idx.candidates(line) == want, line

    def test_gate_is_exact(self):
        an = self._anchors()
        idx = wl.KeywordIndex(an)
        kw_any = re.compile("|".join(f"(?:{a['kw_src']})" for a in an), re.I | re.ASCII)
        for line in ("HEROKU", "new_relic", "a mc b", "sandbox", "plain text", "", "MAILCHIMP"):
            assert bool(idx.may_match(line)) == bool(kw_any.search(line)), line
