"""Regression tests for the six-scanner harness and the repair scripts, one
per defect found in them while they were written. Each was a wrong table or
a wrong number before it was a test."""
import ast
import random
import re

import bench_multitool as mt
import exrex
import repair_autopilot as ra
import repair_gitleaks as rg
import repair_trufflehog as rt


class TestRustPatternsTranslate:
    def test_verbose_mode_drops_whitespace_inside_classes_too(self):
        # Rust's (?x) ignores whitespace in classes, Python's re.X does not
        py, flags = mt.rust_to_python("(?x)(?i)\n\\b ( [a-z0-9 ]{4} ) \\b\n")
        assert py == r"\b([a-z0-9]{4})\b" and flags & re.I

    def test_verbose_mode_drops_comment_groups(self):
        py, _ = mt.rust_to_python("(?x) (ab) (?# a comment ) c")
        assert py == "(ab)c"

    def test_spaced_quantifier_becomes_a_quantifier(self):
        # Nosey Parker writes `.{1, 5}` under (?x); without stripping, Python
        # reads it as the literal text "{1, 5}"
        py, _ = mt.rust_to_python("(?x) a .{1, 5} b")
        assert re.fullmatch(py, "a123b")


class TestKeywordHeads:
    def test_prefix_types_have_no_keyword(self):
        assert mt.keyword_heads(r"\b") == []

    def test_candidates_are_longest_first(self):
        heads = mt.keyword_heads(r"aws_?(?:secret)?\s*=")
        assert heads[0].startswith("aws_?(?:secret)?") and heads[-1] == "a"

    def test_choice_does_not_depend_on_a_lucky_draw(self):
        # '.?' rarely draws an identifier character; the candidate list must
        # be the same whatever the random state
        out = set()
        for seed in range(5):
            random.seed(seed)
            out.add(tuple(mt.keyword_heads(r"(?:github).?(?:api|app)?.?(?:id|key)")))
        assert len(out) == 1


class TestSixToolLabels:
    def test_providers_of_new_tables(self):
        assert mt.provider_of_type("NP:np.github.1") == "github"
        assert mt.provider_of_type("KF:betterleaks.github-pat") == "github"
        assert mt.provider_of_type("KF:veles.secrets/cloudflareapitoken") == "cloudflareapitoken"

    def test_rules_fired_by_new_tools(self):
        assert mt.label_matches("GL:github-pat", "noseyparker", "np.github.1")
        assert mt.label_matches("TH:github", "kingfisher", "betterleaks.github-pat")
        assert mt.label_matches("NP:np.github.1", "detectsecrets", "GitHub Token")
        assert not mt.label_matches("NP:np.github.1", "detectsecrets", "Slack Token")

    def test_lineage_excludes_kingfisher_types_from_gitleaks_comparisons(self):
        src = {"GL": ["GL:a"], "KF": ["KF:b"], "NP": ["NP:c"], "TH": ["TH:d"], "AP": []}
        assert mt.neutral_ids("gitleaks", "trufflehog", src) == ["NP:c"]
        assert mt.neutral_ids("noseyparker", "detectsecrets", src) == ["GL:a", "KF:b", "TH:d"]


class TestAlphabet:
    def test_escaped_quantifier_character_is_a_literal(self):
        # '\+' lost its '+' to the quantifier stripper, leaving a lone '\'
        assert "+" in rg.alphabet(r"endr\+[a-z]{4}", False)

    def test_mid_pattern_flag_makes_the_alphabet_case_insensitive(self):
        # p8e-(?i)[a-z0-9]{32}: the flag was read as atoms '?' and 'i'
        a = rg.alphabet(r"p8e-(?i)[a-z0-9]{32}", False)
        assert {"A", "Z", "-", "p"} <= a and "?" not in a

    def test_scoped_flag_group(self):
        assert "C" in rg.alphabet(r"s\.(?i:[a-z0-9]{24})", False)

    def test_negated_class_round_trips(self):
        cls = rg.negated_class(set("ab-]\\"))
        rx = re.compile(cls)
        assert not any(rx.fullmatch(c) for c in "ab-]\\") and rx.fullmatch("c")


class TestRepairsOnlyWiden:
    """Neither repair may lose a detection the original makes."""

    def test_gitleaks_r2_keeps_every_original_terminator(self):
        # hashicorp-tf-password's alphabet contains '"', which the original
        # terminator accepts; complementing the bare alphabet rejected it
        alpha = rg.alphabet(r'"[a-z0-9=_\-]{8,20}"', False)
        term = re.compile(rg.negated_class(alpha - rg.TERM_CHARS))
        assert all(term.fullmatch(c) for c in "'\"` ;|")

    def test_trufflehog_repair_accepts_whatever_word_boundary_accepts(self):
        body = r"\b(r8_[0-9A-Za-z-_]{4})\b"
        new, nonword = rt.repair_literal(body, False)
        old_rx, new_rx = re.compile(body), re.compile(new)
        for s in ("r8_abcd", 'r8_abcd"', "r8_abcd-x", "r8_abc-", 'r8_abc-"', "r8_abcde"):
            if old_rx.search(s):
                assert new_rx.search(s), s
        assert new_rx.search('r8_abc-"') and not old_rx.search('r8_abc-"')
        assert nonword == ["-"]

    def test_word_alphabets_are_left_alone(self):
        assert rt.repair_literal(r"\b(ghp_[A-Za-z0-9_]{36})\b", False) is None

    def _r2p(self, release, regex, tmp_path):
        """One rule through main_release_r2, as a table of one."""
        src = tmp_path / "t.toml"
        src.write_text(f'[[rules]]\nid = "x"\nregex = \'\'\'{regex}\'\'\'\n')
        rg.main_release_r2(release, str(src), str(tmp_path / "out"))
        name = rg.RELEASES_R2[release][3]
        return rg.tomllib.loads((tmp_path / "out" / name).read_text())["rules"][0]["regex"]

    # Every terminator these groups accept, and characters they do not: the
    # repaired group must accept each string the original accepts after the
    # secret (re.ASCII: Go's \s is ASCII whitespace).
    AFTER = ["", '"', "'", "`", " ", "\t", "\n", ";", '\\"', "\\n", "\\r", "\\'", ")", ",",
             "&", "]", "}", "%", ".", "+", "/", "-", "_", "x", "7", "\\", "|"]

    def test_gitleaks_830_r2p_accepts_everything_the_original_does(self, tmp_path):
        term = rg.RELEASES_R2["8.30"][0]
        old = r"\b(AIza[\w-]{35})" + term
        new = self._r2p("8.30", old, tmp_path)
        key = "AIza" + "B" * 35
        for after in self.AFTER:
            if re.search(old, key + after, re.ASCII):
                assert re.search(new, key + after, re.ASCII), repr(after)
        # it accepts the delimiters the defect is about, and not a
        # character of the secret's own alphabet
        for after in (")", ",", "&", "%", "."):
            assert re.search(new, key + after, re.ASCII) and not re.search(old, key + after, re.ASCII)
        assert not re.search(new, key + "-", re.ASCII) and not re.search(new, key + "x", re.ASCII)

    def test_betterleaks_r2p_keeps_the_escaped_quote(self, tmp_path):
        term = rg.RELEASES_R2["betterleaks-1.9"][0]
        old = r"\b((?:sk|rk)_live_[a-zA-Z0-9]{24})" + term
        new = self._r2p("betterleaks-1.9", old, tmp_path)
        key = "sk_live_" + "Q" * 24
        for after in self.AFTER:
            if re.search(old, key + after, re.ASCII):
                assert re.search(new, key + after, re.ASCII), repr(after)
        assert re.search(new, key + ")", re.ASCII) and not re.search(old, key + ")", re.ASCII)

    def test_generic_rules_are_not_changed(self, tmp_path):
        src = tmp_path / "t.toml"
        rx = r"(?i)[\w.-]{0,50}?(?:key)(?:[ \t\w.-]{0,20})[\s'\"]{0,3}(?:=|:)([\w.=-]{10,150})" \
             + rg.RELEASES_R2["8.30"][0]
        src.write_text(f'[[rules]]\nid = "generic-api-key"\nregex = \'\'\'{rx}\'\'\'\n')
        rg.main_release_r2("8.30", str(src), str(tmp_path / "out"))
        out = (tmp_path / "out" / rg.RELEASES_R2["8.30"][3]).read_text()
        assert rx in out


class TestSubjectRepair:
    """repair_autopilot.py: the boundary changes only widen; the PagerDuty
    change narrows, deliberately, and must still find a keyed value."""

    RULES = {r: (ast.literal_eval(o), ast.literal_eval(n), k) for r, o, n, k in ra.CHANGES}

    def test_boundary_changes_keep_every_original_match_and_add_the_hyphen(self):
        random.seed(1)
        for rule, (old, new, kind) in self.RULES.items():
            if kind != "boundary":
                continue
            core = old[2:-2]  # the credential without its \b anchors
            old_rx, new_rx = re.compile(old), re.compile(new)
            for _ in range(20):
                v = exrex.getone(core, limit=12)
                for after in ('"', "'", ")", ",", " ", "-x", "a", ""):
                    line = f'k = "{v}{after}'
                    if old_rx.search(line):
                        assert new_rx.search(line), (rule, line)
            # A credential ending in '-': the repaired rule reports all of it.
            # The original either misses it or, with a variable-count
            # quantifier, backtracks and reports it one character short.
            v = exrex.getone(core, limit=12)
            cred = v[:-1] + "-"
            if re.fullmatch(core, cred):
                hy = f'k = "{cred}"'
                assert new_rx.search(hy).group() == cred, rule
                m = old_rx.search(hy)
                assert m is None or m.group() != cred, rule

    def test_pagerduty_needs_its_keyword(self):
        old, new, kind = self.RULES["PagerDuty Integration Key"]
        assert kind == "precision"
        word = "abcdefghijklmnopqrstuvwxyz012345"
        assert re.search(old, f'cfg_value = "{word}"')
        assert not re.search(new, f'cfg_value = "{word}"')
        assert re.search(new, f'PAGERDUTY_KEY = "{word}"')


class TestReproducerValuesAreRandom:
    def test_one_generator_per_value(self):
        # random.Random(7).choice() inside the comprehension drew the same
        # character 34 times: 'hf_uuuu...', which the scanners' entropy
        # filters discard
        import importlib.util
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        spec = importlib.util.spec_from_file_location(
            "reproduce_matrix", os.path.join(here, "..", "upstream", "reproduce_matrix.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        for v in (m.HEX, m.HF, m.R8):
            assert len(set(v)) > len(v) // 3, v


def test_exrex_is_seeded_by_random():
    random.seed(3)
    a = exrex.getone("[a-z]{12}")
    random.seed(3)
    assert exrex.getone("[a-z]{12}") == a


class TestClusterStatistics:
    """analysis_multitool.py: the comparisons the TSE manuscript reports
    rest on these, so each is checked on a case worked by hand."""

    def test_sign_test_is_exact_and_two_sided(self):
        import analysis_multitool as am
        assert am.sign_test(4, 0) == 0.125          # 2 * 2^-4
        assert am.sign_test(0, 0) == 1.0
        assert am.sign_test(3, 3) == 1.0

    def test_holm_is_step_down_and_monotone(self):
        import analysis_multitool as am
        adj = am.holm({"a": 0.01, "b": 0.04, "c": 0.03})
        assert adj == {"a": 0.03, "c": 0.06, "b": 0.06}

    @staticmethod
    def _pt():
        # provider p1 has three types (x covers all, y none); p2 one type
        # (y covers it, x not): 3 discordant types for x, 1 for y, but one
        # provider each way
        def rec(lm):
            return {"label_matched": lm, "canonical_rule_ok": 1.0 if lm else 0.0}
        pt = {}
        for i in range(3):
            pt[f"NP:p1.{i}"] = {"provider": "p1", "x": rec(True), "y": rec(False)}
        pt["NP:p2.0"] = {"provider": "p2", "x": rec(False), "y": rec(True)}
        return pt

    def test_clustering_counts_providers_not_types(self):
        import analysis_multitool as am
        r = am.pair_stats(self._pt(), "x", "y", sorted(self._pt()))
        assert (r["only_x"], r["only_y"]) == (3, 1)
        assert (r["providers_favouring_x"], r["providers_favouring_y"]) == (1, 1)
        assert r["p_cluster"] == 1.0

    def test_bootstrap_interval_contains_the_estimate(self):
        import random

        import analysis_multitool as am
        r = am.pair_stats(self._pt(), "x", "y", sorted(self._pt()), rng=random.Random(1))
        lo, hi = r["coverage_difference_ci95_cluster_bootstrap"]
        assert r["coverage_difference"] == 0.5     # (3 - 1) / 4 types
        assert lo <= r["coverage_difference"] <= hi

    def test_one_type_per_provider(self):
        import analysis_multitool as am
        pt = self._pt()
        assert am.one_per_provider(pt, sorted(pt)) == ["NP:p1.0", "NP:p2.0"]
