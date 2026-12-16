"""Grounding: a quoted finding must quote lines that are adjacent in the file."""


class TestQuotesDoNotSpanHunks:
    """A quote may run over consecutive lines of the file, never across a gap."""

    PATCH = (
        "@@ -1,2 +1,3 @@\n"
        " import os\n"
        '+path = request.args["file"]\n'
        " x = 1\n"
        "@@ -80,2 +81,3 @@\n"
        " def run():\n"
        "+    os.remove(tmp_dir)\n"
        " y = 2\n"
    )

    def test_a_quote_stitched_across_two_hunks_is_misquoted(self):
        from app.handlers.pull_request.grounding import MISQUOTED, ground_finding

        quote = 'path = request.args["file"] x = 1 def run(): os.remove(tmp_dir)'
        assert ground_finding({"line": 2, "code": quote}, self.PATCH) == (MISQUOTED, None)

    def test_a_quote_over_adjacent_lines_is_still_grounded(self):
        from app.handlers.pull_request.grounding import GROUNDED, ground_finding

        quote = 'import os path = request.args["file"]'
        assert ground_finding({"line": 2, "code": quote}, self.PATCH) == (GROUNDED, 2)

    def test_a_blank_line_does_not_break_adjacency(self):
        from app.handlers.pull_request.grounding import GROUNDED, ground_finding

        patch = "@@ -1,1 +1,4 @@\n a = 1\n+b = compute(a)\n+\n+c = send(b, url)\n"
        quote = "b = compute(a) c = send(b, url)"
        assert ground_finding({"line": 2, "code": quote}, patch) == (GROUNDED, 2)

    def test_removed_lines_are_adjacent_in_the_old_file_only(self):
        from app.handlers.pull_request.grounding import MISQUOTED, REMOVED, ground_finding

        patch = (
            "@@ -10,4 +10,3 @@\n-a = load()\n+b = 2\n-c = run(a)\n ctx = 1\n-z = 9\n"
            "@@ -50,1 +49,1 @@\n-w = 8\n+w = 9\n"
        )
        # Neighbours in the old file, though an added line sits between them.
        assert ground_finding({"line": 10, "code": "a = load() c = run(a)"}, patch) == (
            REMOVED,
            None,
        )
        # Separated by unchanged context, and by a hunk boundary.
        assert ground_finding({"line": 10, "code": "c = run(a) z = 9"}, patch) == (MISQUOTED, None)
        assert ground_finding({"line": 10, "code": "z = 9 w = 8"}, patch) == (MISQUOTED, None)
