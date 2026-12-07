"""Tests for bench_followsets.py: the Go-to-Python translation, the closed
form of Proposition 1 (three match paths), strategy shapes and the
prediction of real-value outcomes. Rules use invented prefixes."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "benchmarks"))
bf = pytest.importorskip("bench_followsets")

CH = bf.CHARS
EOL = len(CH) - 1


def chars_of(bits):
    return {bf.char_name(CH[i]) for i, b in enumerate(bits) if b == "1"}


ALLOW = r"""(?:[\x60'"\s;]|\\[nr]|$)"""


class TestGoToPy:
    def test_ascii_classes_and_end_of_text(self):
        import re
        p = re.compile(bf.go_to_py(r"a\s$"))
        assert p.match("a\n") and not p.match("a\nb")
        # Go's $ without (?m) is the end of the text, not "before a final newline"
        assert not re.compile(bf.go_to_py(r"a$")).match("a\n")

    def test_inline_flag_lifted(self):
        import re
        assert re.compile(bf.go_to_py(r"zq_(?i)[a-f]{2}")).fullmatch("zq_AB")

    def test_posix_class_refused(self):
        import re
        with pytest.raises(re.error):
            bf.go_to_py(r"[[:alpha:]]")


class TestRuleParts:
    def test_capture_group(self):
        s, e = bf._rule_parts(r"\b(zq_[a-z]{4})" + ALLOW)
        assert s == "zq_[a-z]{4}" and e == ALLOW

    def test_no_capture_peels_trailing_anchor(self):
        assert bf._rule_parts(r"zq_[a-z]{4}\b") == ("zq_[a-z]{4}", r"\b")

    def test_no_capture_no_ending(self):
        assert bf._rule_parts(r"zq_[a-z]{4}") == ("zq_[a-z]{4}", "")


class TestDerivedFollow:
    def test_allowlist_is_value_independent(self):
        bits, shifted = bf.derived_follow(r"\b(zq_[a-z]{4})" + ALLOW, "zq_abcd")
        assert shifted == 0
        assert chars_of(bits) == {"`", "'", '"', "SP", "TAB", ";", "EOL"}

    def test_absorption_for_variable_length(self):
        bits, _ = bf.derived_follow(r"\b(zq_[a-z]{4,8})" + ALLOW, "zq_abcd")
        got = chars_of(bits)
        assert "x" in got and ")" not in got and "A" not in got

    def test_word_boundary_depends_on_last_character(self):
        rule = r"\b(zq_[a-z-]{4})\b"
        letter = chars_of(bf.derived_follow(rule, "zq_abcd")[0])
        hyphen = chars_of(bf.derived_follow(rule, "zq_abc-")[0])
        assert {"-", ")", '"', "EOL"} <= letter and "a" not in letter
        # after a final hyphen only word characters create a boundary
        assert '"' not in hyphen and "EOL" not in hyphen and "a" in hyphen
        # Go's \b is ASCII-only: a non-ASCII letter is a non-word character
        assert "é" in letter

    def test_complement_ending(self):
        bits, _ = bf.derived_follow(r"(zq_[a-z]{4})(?:[^a-z_q]|$)", "zq_abcd")
        got = chars_of(bits)
        assert {")", "&", ",", "-", "EOL", "A"} <= got and "b" not in got

    def test_no_ending_admits_everything(self):
        bits, _ = bf.derived_follow(r"zq_[a-z]{4}", "zq_abcd")
        assert set(bits) == {"1"}

    def test_shift_path(self):
        # the leading part may consume a first '=' and the secret re-aligns
        rule = r"""(?:=){0,2}([a-z=]{6})""" + ALLOW
        two, _ = bf.derived_follow(rule, "=abcde")
        three, shifted = bf.derived_follow(rule, "=abcde", key="k")
        assert two[CH.index("x")] == "0" and three[CH.index("x")] == "1" and shifted


class TestShapes:
    def test_word_boundary_shape(self):
        bits = "".join("1" if (not c or not bf._word(c)) else "0" for c in CH)
        assert bf.shape_of(bits, "zq_abcd", [], set("zq_abcd")) == "word_boundary"

    def test_complement_shape(self):
        alpha = set("abcdefghijklmnopqrstuvwxyz_")
        bits = "".join("1" if (not c or c not in alpha) else "0" for c in CH)
        assert bf.shape_of(bits, "zq_abcd", [], alpha) == "complement"

    def test_quotes_and_none_and_undetermined(self):
        q = "".join("1" if c in ("'", '"') else "0" for c in CH)
        assert bf.shape_of(q, "zq_abcd", [], None) == "quotes"
        assert bf.shape_of("1" * len(CH), "zq_abcd", [], None) == "none"
        assert bf.shape_of(q, "zq_abcd", "timeout", None) == "timeout"

    def test_absorbed_sets_times_out_instead_of_hanging(self):
        evil = "(a+)+$"
        got = bf.absorbed_sets([("ok", "zq_[a-z]{2,3}", "zq_ab"),
                                ("slow", evil, "a" * 40 + "!")], timeout=2.0)
        assert got["slow"] in ("timeout", [])
        assert CH.index("c") in got["ok"]


class TestPredict:
    def row(self, chars, last="a"):
        return {"last": last, "F": "".join("1" if bf.char_name(c) in chars else "0" for c in CH)}

    def test_class_votes(self):
        rows = [self.row({'"', "'", "`", "EOL"})]
        assert bf.predict_one(rows, "quote", False) == "detect"
        assert bf.predict_one(rows, ")", False) == "miss"
        rows = [self.row({'"', "EOL"})]
        assert bf.predict_one(rows, "quote", False) == "ambiguous"

    def test_sample_with_same_ending(self):
        rows = [self.row({")"}, last="a")]
        assert bf.predict_one(rows, ")", True) == "no_sample_with_same_ending"
        assert bf.predict_one([], ")", False) == "no_follow_set"

    def test_multi_character_followers(self):
        flat = [x for v in bf.MULTI.values() for x in v]
        all_ok = {"last": "a", "F": "1" * (len(flat) + 1)}
        mixed = {"last": "a", "F": "".join("1" if x == '\\"' else "0" for x in flat) + "1"}
        assert bf.predict_one([], "\\", False, None) == "no_multi_character_battery"
        assert bf.predict_one([], "%", False, [all_ok]) == "detect"
        assert bf.predict_one([], "\\", False, [mixed]) == "depends_on_characters_after_backslash"


class TestPredictByRule:
    def row(self, chars, last="a"):
        return {"last": last, "F": "".join("1" if bf.char_name(c) in chars else "0" for c in CH)}

    def test_any_rule_detecting_suffices(self):
        per_rule = {"zq-a": [self.row({'"'})], "zq-b": [self.row({")"})]}
        assert bf.predict_by_rule(["zq-a", "zq-b"], per_rule, None, ")", False) == "detect"
        assert bf.predict_by_rule(["zq-a"], per_rule, None, ")", False) == "miss"

    def test_all_must_miss_for_a_miss(self):
        per_rule = {"zq-a": [self.row({'"'})]}
        # a rule without a follow set blocks a 'miss' prediction
        assert bf.predict_by_rule(["zq-a", "zq-c"], per_rule, None, ")", False) == "no_follow_set"
        assert bf.predict_by_rule([], per_rule, None, ")", False) == "no_rule_in_canonical_line"

    def test_merge_rules(self):
        main = {"s": {"per_rule": {"zq-a": [1]}}}
        bf._merge_rules(main, {"s": {"per_rule": {"zq-a": [2], "zq-b": [3]}}, "t": {}})
        assert main == {"s": {"per_rule": {"zq-a": [1, 2], "zq-b": [3]}}}


def test_targeted_values_match_their_generators():
    import re
    got = dict(bf.targeted_types())
    for tid, _key, gen in bf.TARGETS:
        assert len(got[tid]) == bf.SAMPLES_PER_TYPE
        assert all(re.fullmatch(gen, v, re.ASCII) for _k, v in got[tid])
    # the narrowed rule the battery's older table missed
    assert all(re.fullmatch(r"(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16}", v)
               for _k, v in got["TG:aws-access-token"])
    head = got["TG:jwt"][0][1].split(".")[0]
    assert head.startswith("eyJ")


def test_table_rule_id():
    assert bf._table_rule_id("GL:zq-token") == "zq-token"
    assert bf._table_rule_id("KF:betterleaks.zq-token.2") == "zq-token"
    assert bf._table_rule_id("KF:kingfisher.zq") is None
    assert bf._table_rule_id("TH:zq") is None
