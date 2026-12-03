<!-- DRAFT — not posted. Target: gitleaks/gitleaks -->

# Rules miss a secret followed by `)`, `,`, `&`, `]`, `}` or a backslash

## Summary

Most rules in the default `config/gitleaks.toml` end in a terminator group
that lists the characters allowed after the secret. In 8.30.1 it is

```
(?:[\x60'"\s;]|\\[nr]|$)
```

so a secret is only reported when it is followed by a backtick, a quote,
whitespace, `;`, an escaped `\n`/`\r`, or the end of input. A credential
written as a function argument (`Client(key=…)`), in a list or call
(`…, retries=3`), or in a query string (`?key=…&page=2`) is not reported.

151 of the 222 rules in 8.30.1 end in this group (static count of the
table). The same behaviour is present in 8.21.2, where the group was
written `(?:['|\"|\n|\r|\s|\x60|;]|$)`.

## Reproduction (8.30.1, default config)

Made-up values; random rather than sequential so that no placeholder or
entropy filter is involved.

```
$ cat a.txt
bittrex_key = "8b0e7153bf7c3706d85c524e44006655"
$ cat b.txt
client = Client(bittrex_key=8b0e7153bf7c3706d85c524e44006655)
$ cat c.txt
url = "https://api.example.com/v1?bittrex_key=8b0e7153bf7c3706d85c524e44006655&page=2"
$ cat d.txt
client = Client(bittrex_key=8b0e7153bf7c3706d85c524e44006655, retries=3)
$ cat g.txt
login(hf_<34 letters>)
$ gitleaks detect --source . --no-git --report-format json --report-path r.json
```

| file | 8.30.1 | 8.30.1 with the change below |
|---|---|---|
| a.txt (quoted) | found | found |
| b.txt (`)`) | **missed** | found |
| c.txt (`&`) | **missed** | found |
| d.txt (`,`) | **missed** | found |
| g.txt (Hugging Face, `)`)¹ | **missed** | found |

(8.21.2 behaves the same, and additionally misses a Hugging Face token
followed by a newline; 8.30.1 fixed that case.)

¹ `<34 letters>` stands for a random 34-letter value: a literal one here
would be flagged as a Hugging Face token by secret scanning (GitHub's push
protection rejected this draft for that reason). `reproduce_matrix.py` in
the replication package writes every case with seeded values.

## In real code

This is not only a property of test strings. We collected 16,094 literals
of provider formats (Google, GitHub, Stripe, Grafana, …) from public code
(GitHub code search, each file pinned by commit; values never stored or
used) and scanned each one twice with 8.30.1: as `cfg_value = "<value>"`,
and in the line where it was written.

- Gitleaks reports 7,214 of them in the first form. In the line where they
  were written it misses **748 (10.4%)**; outside test and documentation
  paths, 358 of 4,787.
- Replacing **only the character after the value** with a space makes
  Gitleaks report every one of the 748: the following character is the
  cause. Most often it is `&` (232), a backslash (159), `)` (121), `%` (87).
- The largest group outside test code is Google API keys in URLs: 181
  missed, 153 of them followed by `&` (`…?key=AIza…&callback=…`), 176 of
  them outside test and documentation paths.
- For comparison, 8.21.2 missed 282 real AWS keys; 8.30.1, whose AWS rule
  ends in `\b` instead of the group, misses 2.

## Scale

We generated values for 1,238 credential types from five scanners' rule
tables (20 per type) and embedded each in a battery of source contexts
(quoted, unquoted, YAML, JSON, `.env`, URL query, call argument, list, …).
Of the 440 types 8.30.1 detects under a rule for the same provider, a
trailing `)` defeats every value for **315**, `&` in a query string for 316,
and a trailing `, …` for 200 (8.21.2: 302 of 427 for `)`). A full-table run
on 8.21.2, 40 values per rule from each rule's own pattern, finds every one
of the 133 analysed rules that end in the group fragile, and 48 of the 50
that do not end in it robust.
Method and data: <!-- link to the paper / replication package -->.

## Suggested change

Either of two edits, on every rule that ends in the group except
`generic-api-key` (150 rules in 8.30.1). Both only add accepted
characters, so no existing match is lost; the secret is still the first
capture group and the terminator is still consumed, as now.

**A. Add the missing delimiters** (minimal):

```diff
-([a-z0-9]{32})(?:[\x60'"\s;]|\\[nr]|$)
+([a-z0-9]{32})(?:[\x60'"\s;,)\]}>&<\\]|\\[nr]|$)
```

**B. End the secret where its alphabet ends**: replace the class with the
complement of the characters the secret can contain, keeping everything the
current group accepts, e.g. for `gcp-api-key`:

```diff
-\b(AIza[\w-]{35})(?:[\x60'"\s;]|\\[nr]|$)
+\b(AIza[\w-]{35})(?:[^\-0-9A-Z_a-z]|\\[nr]|$)
```

On the real values above, A recovers 647 of the 748 misses and B 722; what
B leaves (26) are values followed by `_`, `-` or `.`, characters of the
secret's own alphabet, where a rule cannot know the secret has ended.
`repair/repair_gitleaks.py --release 8.30` (A) and `--release-r2 8.30` (B)
in the replication package apply them to the whole table.

`azure-ad-client-secret` has a terminator of its own,
`(?:$|[\\'"\x60\s<),])`, which accepts `)` and `,` but not `&`; neither
edit touches it.

## False-positive check

Gitleaks 8.30.1 with the original table and with each changed table over
the same 38,309 files (9,870,820 lines) of 31 open-source projects in nine
languages: 1,057 findings each, **0 added, 0 removed**. On the 16,094 real
values, neither change loses a detection the original makes.

## Notes

- `generic-api-key` is deliberately left out. Applying the same change to it
  on 8.21.2 added 25 findings on the corpus above, every one a test fixture,
  mock or placeholder (19 of them before a backslash); for the provider
  rules the change added none.
- A secret inside an escaped JSON string,
  `payload = "{\"bittrex_key\": \"…\"}"`, is still missed with the change:
  the backslash is rejected on the *leading* side, between the keyword and
  the value. That is a separate issue and not addressed here.
