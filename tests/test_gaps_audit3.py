"""
Audit round 3 of the test-gap section (gaps.py). Each test failed on the
code before the fix it names.
"""

from unittest.mock import MagicMock, patch

from app.handlers.pull_request import gaps as G


class TestCallsAreNotDefinitions:
    def test_a_call_handed_a_callback_is_not_a_method(self):
        patch_ = (
            "@@ -1,2 +1,4 @@\n function load() {\n"
            "+  setTimeout(function () {\n+  }, 10);\n"
            "+  describe('x', function () {\n }"
        )
        assert "setTimeout" not in G.changed_symbols(patch_)
        assert "describe" not in G.changed_symbols(patch_)

    def test_keywords_are_not_symbols(self):
        assert G.changed_symbols("@@ -1 +1,2 @@\n+else: total = 1\n+try: value = 2") == []

    def test_real_methods_are_still_found(self):
        patch_ = (
            "@@ -1 +1,3 @@\n+  async fetchData(url: string): Promise<void> {\n"
            "+  render() {\n+  private static compute(a, {b, c}) {"
        )
        assert G.changed_symbols(patch_) == ["fetchData", "render", "compute"]


class TestProofNeedsTheQuotedLineAdded:
    SRC = (
        "@@ -1,4 +1,6 @@\n def get(d, key):\n     try:\n         return d[key]\n"
        "+    except KeyError:\n+        raise\n     raise LookupError(key)"
    )

    def test_an_unchanged_line_containing_a_short_added_one_is_not_proof(self):
        gap = {"untested_line": "raise LookupError(key)", "function": "get"}
        assert G._proof_of_gap(gap, self.SRC, "") == ""

    def test_the_added_line_itself_still_is(self):
        gap = {"untested_line": "raise", "function": "get"}
        assert G._proof_of_gap(gap, self.SRC, "") != ""

    def test_two_added_lines_joined_and_a_comment_still_count(self):
        added = ["if not ok:", "raise ValueError('x')"]
        assert G._quotes_added_code("if not ok: raise ValueError('x')", added)
        assert G._quotes_added_code("raise ValueError('x')  # bad input", added)


class TestTheGapIsAboutTheMostSpecificSymbol:
    def test_method_not_class(self):
        gap = {"function": "Cart.apply_discount"}
        assert G._changed_symbol_named(gap, ["Cart", "apply_discount"]) == "apply_discount"

    def test_a_tested_class_does_not_demand_proof_for_its_untested_method(self):
        gap = {"file": "a.py", "function": "Cart.apply_discount"}
        assert G._referenced_symbol(gap, ["Cart"], ["Cart", "apply_discount"]) == ""
        kept = G._verify_against_tests(
            [gap], ["Cart"], [{"filename": "a.py", "patch": ""}], [], MagicMock(),
            ["Cart", "apply_discount"],
        )
        assert kept == [gap]


class TestGapsBelongToTheirFile:
    def test_a_function_of_another_file_is_not_a_gap_here(self):
        gaps = [{"file": "b.py", "function": "parse"}]
        with patch.object(G, "_in_repository_tests", return_value=False):
            kept = G._check_repository_tests(
                gaps, {"a.py": ["parse"], "b.py": ["render"]}, "o/r", "t", MagicMock()
            )
        assert kept == []

    def test_a_gap_against_a_test_file_or_readme_is_dropped(self):
        files = [
            {"filename": "app/x.py", "status": "modified",
             "patch": "@@ -1 +1,2 @@\n+def do_work(a):\n+    return a"},
            {"filename": "README.md", "status": "modified", "patch": "@@ -1 +1 @@\n+hi"},
        ]
        answer = {"has_gaps": True, "gaps": [
            {"file": "README.md", "function": "do_work", "risk": "high", "suggested_test": "t"},
        ]}
        with patch.object(G.router, "ask", return_value=(answer, {})), \
             patch.object(G, "_in_repository_tests", return_value=False):
            out = G._detect_test_gaps({}, "o/r", 1, files, "t", MagicMock(), MagicMock())
        assert out == ""


def test_the_why_list_keeps_the_function_name_to_one_short_line():
    files = [{"filename": "app/x.py", "status": "modified",
              "patch": "@@ -1 +1,2 @@\n+def do_work(a):\n+    return a"}]
    name = "do_work\n\n# Injected heading\n" + "x" * 300
    answer = {"has_gaps": True, "gaps": [
        {"file": "app/x.py", "function": name, "risk": "high", "suggested_test": "t"},
    ]}
    with patch.object(G.router, "ask", return_value=(answer, {})), \
         patch.object(G, "_in_repository_tests", return_value=False):
        out = G._detect_test_gaps({}, "o/r", 1, files, "t", MagicMock(), MagicMock())
    assert "\n# Injected heading" not in out
    assert "x" * 100 not in out
