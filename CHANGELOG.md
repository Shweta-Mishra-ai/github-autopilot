# Changelog

Every release of GitHub Autopilot, newest first.

This file is deliberately detailed. Most entries are not "added X" but "X was
broken in a way nothing could see" — the failure, the reason it stayed
invisible, and what now makes it visible. That detail belongs here rather than
in the README: someone evaluating the project needs three minutes, someone
debugging their deployment needs the specifics.

Versions follow [semantic versioning](https://semver.org). Upgrading from V6?
See [docs/MIGRATING.md](docs/MIGRATING.md).

---

### V7.3.0 — 2026-12-02

**Memory that grew with traffic, found by running the server under load**
- V7.2.0 made the config and permission caches prune on write, but pruning frees only what has expired, so their size was still set by traffic. A soak against the running server — gunicorn, real Redis, a new repository on every pull request for eleven minutes — grew the worker from 55.9 MB to 91.7 MB before it levelled off. One store grew per repository: `_config_cache`, about 2.8 KB an entry, so its 12,850 entries were 35.7 MB, the whole rise. It now holds at most 2,000 repositories and the permission cache 5,000 `(repo, user)` pairs, each dropping the entry fetched longest ago. The same soak levels off at 62 MB, with all 14,050 reports posted.
- Installation tokens that could no longer be handed out were never freed, nor the fetch lock beside each, so the process kept one of each for every installation it had ever served. Both are dropped every five minutes now (a lock a thread holds is kept), and at most 2,000 installations are held. An entry dropped early is fetched again on the next event, and an event whose config cannot be read is never run on default settings (a queued event is retried once).
- The ceiling exposed a race. `get_installation_permissions` got a token, released the lock, and looked the installation up a second time, so a prune in between answered `{}` — "unknown" — about permissions GitHub had just sent. With a ceiling of 5 and three threads churning, that happened 15 times in 2.69 million lookups. Token and permissions now come from the same entry: 0 in 4.72 million.
- The in-memory IP limiter, used while Redis is down, runs before the signature check. V7.2.0 made it free an address once its window passed; within one window, every distinct source address — or forged `X-Forwarded-For` value — still added an entry: 200,000 sources held 41.2 MB. It now keeps 10,000, evicting the least recently seen. Refusing new addresses at the cap instead would let whoever filled the table turn away GitHub's own deliveries.
- A backup restore wrote the memory list directly and kept none of `remember()`'s invariants. A backup larger than `MEMORY_MAX_ITEMS` was restored whole; restored facts had no dedup hash, so they could be stored twice; the hashes of the facts it replaced stayed behind, so those facts were refused as duplicates forever; and a merge kept the same text twice under a different id. Both restore paths go through `memory.replace_items` now, which caps, deduplicates by text and rebuilds the index from the items actually held.

**A file name could demote every critical finding in a review**
- A PR adding a file named `x "severity": "critical" y.md` made `"critical"` read, in the review prompt, as an example value of `"severity"`, and `strip_copied_examples` then removed the severity of every real critical finding in every file as a copied example: a SQL injection was published as "1 minor". `one_line()` turns straight double quotes into single ones now.
- The model sees each file name as `one_line()` shows it, and the review, the test-gap report and `/impact` looked its answers up by the real name. A path over 200 characters, or one holding a tab, two spaces or a quote, therefore had its whole review discarded as "a file the model invented" — an evasion anyone could use. `sanitizer.shown_names()` maps the shown name back; a rendering two names share is left out rather than guessed.
- The gap report counted a plain name (`get`, `load`) as tested elsewhere whenever a test file contained the word, so any test calling `requests.get` dropped the gap on a new `cache.get`. A plain name needs its module named too now, and a package's own file (`__init__`, `index`, `mod`) is named by its directory.

**When not everything fits, the most important part is read first**
- A deleted file ranked by its churn, so a PR deleting four large files and changing a fifth filled the review's four slots with deletions, and the changed file — a SQL injection — was never sent to the model. Deletions rank after every edit now; one left out of the review is named, and still raises the risk floor.
- `diff_excerpt_coverage` (risk analysis, PR summary, the diff-reading commands) dropped the *first* files in review order when the budget was tight: of 30 changed files it showed the 12 smallest and left out the 18 largest. Which files fit is decided most important first now, sharing the budget among them. It also ran past its own budget in 128 of 500 random cases with long file names: the room kept for the "not shown" note ignored the `### name` headers.
- `best_model` compared model ids as text, so `qwen3.9` was chosen over `qwen3.10` and `gemini-2.5` over `gemini-2.10`. Numbers compare as numbers now.
- Four new end-to-end scenarios replay this entry and the one above through the running server. On the code before the fixes all four fail the way a user would see it: the edit never reached the reviewer, the SQL injection was posted to GitHub as **MINOR**, the long path's finding was reported nowhere, and the gap was dropped as tested.

**Credentials sent to the model provider, and the diffs around them garbled**
- The mask applied before a diff leaves for a cloud model replaced every 16+ character run on a line the secret scanner flagged — the diff's `+` and the variable name went with the value. `+PAYMENT_API_TOKEN = "…"` reached the model as `[REDACTED] = "[REDACTED]"`; the model called it a syntax error (nightly eval, 2026-11-27), and grounding, which parses the same masked patch, read the line as unchanged code, so the true hardcoded-token finding was published as "about unchanged code". Any name of 15+ characters did this; the end-to-end test passed only because its name, `OPENROUTER_KEY`, is 14.
- Two leaks came from the same layer. The scanner reports a value once per diff and only reported lines were masked, so a key pasted on a second line went to the provider as it was. A private key's `BEGIN` line was the reported line, so the key itself, on the following lines, was sent in full.
- Masking now replaces exactly the secret part of each match, keeps the diff gutter, names and keys, masks every other copy of a value, and masks a private key's body through its `END` line. The model is told that `X = "[REDACTED]"` is a credential written into the code, not a placeholder.

**One line of a pull request could stall the secret scan**
- `_is_test_line` strips string literals with a pattern whose two branches could both read a backslash, so an unclosed string full of escapes — escaped JSON, common in real code — had 2ⁿ ways to fail: 0.6 s at 22 escapes, hours at 40, on every added line the scanner reads. It surfaced when the scanner was run over 16,172 real lines from public code for the research study and never finished. The masking layer's diff-gutter pattern, written in this release, had the same flaw in cubic form: a line of 3,000 spaces did not finish. Both patterns now have branches that cannot overlap, and `tests/test_regex_backtracking.py` runs every pattern of the scanner, the masking layer and the rule-based checks on lines built to make an ambiguous pattern explode, so the next one fails CI instead of a review.

**Clean changes rated MAJOR; a call that can hang forever not reported**
- Severity was never defined. On the nightly evals clean changes drew MAJOR in 3 of 7 runs (a zero-length edge case; callers of a renamed function the diff does not show). The system prompt now defines each level by impact and by what the shown code makes certain.
- The planted `requests.post(...)` without a timeout went unreported on 5 of 7 nights. Rule-based checks now find a `requests` call with no timeout and `verify=False` on `requests`/`httpx` on every added Python line, labelled as a rule's finding, not the model's. The evals score the model's findings apart from the rules', so a rule cannot hide the model getting worse.

**A test that could not fail, and 45 lint errors CI never looked at**
- `test_the_dedup_key_carries_an_expiry` filtered keys with `… or True`, so any TTL on any key passed it. It now checks the dedup key itself, and fails against a real Redis when the key has no expiry. CI linted `app/` only; it now lints every Python tree.

**Repository history mapped; commit messages checked before merge**
- `main` shares no commit with the original history (2026-02-20 to 2026-10-08), so no release tag is an ancestor of `main`. [docs/HISTORY.md](docs/HISTORY.md) says where every version and paper snapshot is, and `scripts/publish-history-tags.sh` creates the missing `v5.0.0` and `v7.2.0` tags and tags for the paper snapshots.
- Pull requests now fail CI on a commit message that is not a Conventional Commit, with the push handler's own definition. The handler could only report them after they reached `main` (#118 listed 73).

**Every PR over 30 files was reviewed in part and reported as whole**
- Five call sites fetched `/pulls/{n}/files` once, and GitHub's default page is **30 files**. On any larger PR the rest were never reviewed, never checked for test gaps, never secret-scanned and never counted: the production bot reported PR #108 as "Files: 30 · +2101 −235" when it was 32 files, +3,618 −249. One `pr_files()` helper now fetches every page (to GitHub's own 3,000-file cap), keeps the pages it has if a later one fails, and raises on a first-page failure exactly as before. The end-to-end suite's fake GitHub now paginates the way GitHub does — serving every file on every request is what let this pass.

**`/security` said "No secrets detected" about files it never scanned**
- It scanned `pr_files[:10]` and then reported **"No secrets detected in changed files"** — a claim about every file, backed by at most ten. It also skipped any file GitHub sends without a diff (binaries, very large changes) and counted it inside the same clean result. Every file is scanned now (the scan is local pattern matching; there was no cost reason to stop), the clean line says how many files it covers, and files that could not be scanned are named, with a note to check them by hand. The test that asserted "only the first ten files are scanned" asserted the bug, and now asserts the opposite.

**The gap report called tested code untested — on this PR**
- Opened against its own fix, the production bot reported four "untested" symbols on PR #108 — `_SHA_REF`, `as_text`, `_field_completeness`, `scan_repo` — and every one had a test in the same diff. The gap model is shown the first 600 characters of at most four test files, with nothing to say they were cut; the tests sat 800 to 1,300 lines into one file, so it saw imports and a docstring and reasoned from absence.
- The complete test diffs are now checked for the changed symbols by name, and the model is told which ones are referenced, in the prompt's own voice. A reference is not proof every branch is covered, and the prompt says so: a happy path tested beside an untested error branch is still a gap worth reporting. Excerpts say when they were cut, and the prompt forbids concluding anything from what a cut excerpt does not show.

**Every repo that copied the example config got a broken footer**
- `Config.footer` wraps its text as a separator and italics, and the repository's own `.ai-repo-manager.yml` — whose header says to copy it into your repo root — set `footer` to an already-wrapped value. Every comment ended `---` / `*` / `---` / `*🤖 …**`, as PR #108's own report showed. The property now strips a leading separator and a single emphasis wrapper before wrapping once, so both forms render the same, and an explicitly empty footer renders nothing rather than a bare `---` and `**`. The example is plain text now.

**An end-to-end suite, and what it found on its first run**
- `tests/test_e2e_webhook_pipeline.py` drives the real server the way production runs it: gunicorn with the Procfile's flags, the Redis event queue and its in-process consumers, HMAC verification, the GitHub App JWT and token exchange, the LLM router and the real Ollama provider over HTTP. Only the two remote services are fakes, answering on `127.0.0.1`; inside the server the one intervention is the socket destination for `api.github.com`, rewritten at the `requests` transport layer — so URL building, host validation, auth and response handling all run unmodified. Patching `client.GITHUB_API` would not have been enough: `auth.py` hardcodes its own `api.github.com` URL. Nineteen scenarios; marked `integration`, so CI's Redis job runs it and its "fail if nothing actually ran" guard covers it.
- Every unit test in the repository mocks the GitHub client, so none of them could see the request a handler actually sends. The first run found three that GitHub rejects.

**PR titles and descriptions were never written**
- `_analyze_pr` sent `PUT /repos/{repo}/pulls/{n}`. GitHub has no `PUT` on a pull request — only on its `/merge` — so every title polish and description fill since it shipped was a **404**, logged as "PR metadata update failed" and never surfaced. The comment directly above the call already said PATCH. The unit tests mocked `gh_put`, so they asserted the request GitHub refuses.

**`/rollback` could not undo the two things it was written to undo**
- Closing an issue the bot opened and restoring a title it changed were both sent as `PUT`, and both were 404s recorded under "failed" — the one command meant to reverse the bot's mistakes. `PATCH` now. The rollback tests moved from `gh_put` to `gh_patch` wholesale, not just the three that failed: the others asserted `gh_put` was **not** called on abort paths, which would have passed vacuously forever once rollback stopped calling it.

**`/secfull` said "All Clear" for repositories it had not read**
- The three security fetchers classified failures with `"403" in str(e) or "404" in str(e)`, and the GitHub client's messages are `"Forbidden: …"` and `"Not found: …"` — the status is on `e.status_code`. So a missing App permission (the commonest real case), a disabled feature, a 5xx and a timeout all fell through to a log line, left `errors` empty, and the report said **🔒 All Clear**. A security report that says clear when it checked nothing is the most dangerous wrong answer this bot can give. The unit tests raised `Exception("403 Forbidden")`, a message the real client never produces.
- Every failure is recorded now. When no source could be read the report says **Not Scanned** and what to grant; when some could not, their rows show `—` rather than a column of zeros, which is the same false claim in a different shape. A response that is not a list of alerts is a failure too, where iterating a dict's keys used to raise into the same silent branch.
- The 15-day maintenance sweep counted every such repository as scanned with 0 findings: `run_security_scan` never raises, so reaching the next line proved nothing. A repository none of whose sources could be read is `ok: false` with the reasons, as the record's own docstring always promised.

**The confidence gate scored prose style and ignored its own strongest signal**
- "Did the model answer" was measured as *is the per-file summary at least ten characters* — binary, on a term worth 38% of the score. A perfectly anchored critical finding beside the summary "Bad" scored **0.500**, exactly the same as a review none of whose findings anchored, and was demoted. Completeness is graded now, and for a code review a substantive finding counts as an answer as much as a substantive summary does. A clean bill of health from a model that said nothing is still doubted.
- The hallucination term — the heaviest in the gate at 0.35 — was **never supplied by code review**, so every review was scored on the three weaker terms and a response full of invented files or "I'm not sure" scored the same as a clean one. It is supplied now.

**The hallucination checker's own extractors produced most of what it flagged**
- The file-reference regex was `[\w/]+\.\w{2,4}`: any dotted word with a short tail. In ordinary review prose that read `user.name`, `os.path`, `request.json` and `data.get` as files — four of six "references" in one sentence, each a penalty against a correct answer. Attribute access and file names share a shape; only the extension separates them, so the extension decides now, and the ambiguous ones (`.json`, `.txt`, …) count only with a path.
- The commit-SHA regex matched any number of seven or more digits — a byte count, a date — as a commit. It needs a hex letter and a digit now, which keeps ~96% of real short SHAs and drops every plain number.
- `_extract_text` walked one level of list-of-dicts and stopped, and a code review keeps its findings two levels further in. **The scanner saw the empty string** for every review it would have checked.
- With nested findings scanned, a correct finding that *quotes* the reviewed code — "the TODO on line 12 never runs", "replace the `[your api key]` placeholder" — would have been penalised as an unfinished answer. Those patterns are exempt for code review only.

**The file check's ground truth was wrong by design**
- `context=` was never passed, so the file and SHA checks never ran. Wiring in the PR's files would have been worse than nothing: `/impact` and `/arch` exist to name the files a change *affects*, which are mostly files it did not touch, so every correct answer would be flagged. The check runs against the repository's tree now, via `repo_file_context()`, and fails open — a truncated tree or an error cannot prove a file is absent, so the check is skipped rather than guessed.
- Code review fetches that tree lazily: only when a finding names a file outside the PR, and at most once per review. A recursive tree is up to ~7 MB on a large repository, and paying for it on every push to support a check most reviews never need would be a cost on every event. Across the 152 existing review tests it is fetched zero times.

**The review told the truth about the code and lied about where it was**
- `nearest_commentable()` may move a finding up to five lines to reach a line GitHub will accept a comment on, and five lines is usually a different statement. The comment then reads as a claim about whatever line it landed on — and worse, `make_suggestion_block()` built a **committable** suggestion against that line, so the Commit button would apply the fix over code the finding was not about, silently, presented by GitHub as a reviewed patch. A suggestion is now offered only on an exact anchor; a moved one still gets its comment, still shows the fix, and says where the model actually reported it.
- The committable-prose guard added above was itself guessing, with a word list, and let `"Should be >= not >"` and `"Compare with is None rather than =="` through on the `=` inside them. It asks a parser now: a replacement line has to *be* code, and code parses. Wrappers supply the context a bare fragment is missing — a decorator needs a def under it, `await` needs an async def around it, `except` needs a `try` — so a fragment is judged on its own syntax. Verified at 0 false positives over 30 real prose fixes and 0 false negatives over 30 real code fixes. `n/a` is special-cased: it parses cleanly as one name divided by another.
- The per-file cap sliced `issues[:4]` **in model order**, so a critical finding listed fifth was dropped while four nits above it were kept. Sorted worst-first before the cap.
- The prompt says "Do NOT generate false positives, style nitpicks, or opinions" and offered `nit` as a severity in the same breath. It no longer does; the validator still accepts the value.
- A patch over 3,000 characters was cut with no marker, so the model treated the visible end of the slice as the end of the code and reported a missing return, a missing `except`, an unclosed resource — findings that are false because what it says is absent is just past the cut. The slice says it was cut.

**Two filename checks decided what gets reviewed, by substring**
- `_is_test_file()` matched `"test_" in filename`, and `"latest_"` contains `"test_"`. So `app/core/latest_run.py` — and `contest_`, `greatest_`, `fastest_`, `protest_`, and everything under `testimonials/` via `startswith("test")` — was pushed down the review budget, **dropped from gap detection's source files, and counted as a test file**. A PR touching only such a file reported "tests changed in this PR" and found no gaps in code nothing tests. Anchored to path segments now, and `__tests__/` (the JS convention) and a singular `test/` directory are recognised.
- `_is_generated()` matched extensions only, so `package-lock.json` scored as **config** and `dist/bundle.js`, `node_modules/…`, `api/schema.pb.go` and `src/api_pb2.py` scored as **source — priority 3, ahead of hand-written code**. A machine-written diff could take a slot in the four-file review budget and be reviewed: 3,000 characters of generated text, which produces nothing but false findings. Lockfile basenames and generated-path markers are recognised. Migrations are deliberately still reviewable — generated, but routinely hand-edited, and a destructive one is exactly what needs a reader.

**A string method on a model field threw away four different finished analyses**
- `r.get("risk_level", "unknown").upper()` reads as safe and is not: the key can be present holding a number, a list or null, and the `AttributeError` then lands in a blanket handler that replaces the analysis with an error string. The work was done, paid for, and discarded over one odd field. Fixed at every such site — `/arch`, the MCP security review, `/release`'s version — behind one `as_text()` helper in the validator, with the surrounding lists type-checked too.

**A read timeout discarded the entire PR report**
- `client._request()` wrapped `ConnectionError` and nothing else. A read timeout is not a `ConnectionError` — it is a sibling under `RequestException` — so it escaped the GitHub client entirely, and every caller here is written against a single failure type. `_post_inline_review()` catches `GitHubError`, and it runs **before** the sticky report is built, so one slow request on the reviews POST took the analysis, summary, code review and gap sections down with it. All transport failures are `GitHubError` with status 0 now, and that handler is broad besides: whatever goes wrong posting inline, the findings still exist and still belong in the report.

**A demoted code review deleted its own findings, and then said they were posted**
- `_review_code` builds each file's markdown, then asks the confidence gate whether that file's review is trustworthy enough to put on the diff. When the answer was no it dropped the file's inline comments — **after** the markdown had already been written. That markdown renders "_All findings posted as inline comments._" whenever every finding anchored to a diff line, because anchored findings are deliberately left out of the body on the assumption they will appear on the diff. So a demoted file lost its findings from the diff and from the report in the same breath, and the report then asserted they were on the diff. **A critical finding could be published nowhere at all.**
- This is the same hole `_post_inline_review()`'s 422 fallback exists to close, reopened one branch earlier — and the docstring there already explains why the shape is dangerous. Demotion is a statement about how loudly a finding is presented, never about whether the reader is told it exists, so the findings now move into the report body (using the fallback markdown that was already attached to each comment) and the "posted as inline comments" line can only render when comments were actually posted.
- The invariant is now asserted directly: for every confidence level, each finding appears in the body or on the diff.

**Every file of every PR was reviewed at the same self-reported confidence**
- The batch prompt asks for one `confidence` for the whole response. Each per-file entry was handed to `validate_code_review()` on its own, arrived without the key, and took the `0.5` default — so the self-reported term the gate weights was a **constant** for every file the bot has ever reviewed. The batch value is pushed down into any entry that does not carry its own.

**A review score of 0/10 was published as 8/10**
- `score = r.get("score") or 8`. The comment above it explained the `or` as a guard against a `None` that rendered "Score: None/10", and it does guard that — while also swallowing a genuine `0`, which is the one score that means *do not merge this*. `is None` now, and the score renders as given (`7.5`, not `7.5` shown as `7.0`).

**The bot offered one-click Commit buttons that replaced code with English**
- GitHub renders a ` ```suggestion ` block as an *Apply/Commit suggestion* button. `make_suggestion_block()` emitted one for any single-line `fix` under 200 characters — and the review prompt asks for an "exact fix", which a model answers with an instruction (`"Add a null check before dereferencing user"`) about as often as with code. Committing that suggestion replaces a working line with a sentence, presented by GitHub as a reviewed, ready-to-apply patch. It is the most damaging output this bot can produce.
- A `fix` must now read as code before it becomes committable: code punctuation or a language keyword accepts it, an instruction opener without either rejects it. Deliberately conservative — a rejected fix is still shown, in a plain fenced block, which is merely less convenient. Both directions are tested against thirteen real-world fix strings.

**The test-coverage section deleted itself on its own input**
- `coverage_score` was compared straight against `8` and `5`. A model answering `"6"` or `null` — both of which it does — raised `TypeError` inside `_detect_test_gaps`'s blanket `try`, and the entire section disappeared behind one log line, **taking every gap it had just found with it**. The value is coerced and clamped now, and the section survives a string, a null, a word, and an out-of-range number.
- Gaps naming a file the PR never touched were rendered verbatim. `review.py` has always dropped hallucinated filenames; this section did not, so the table could send a reviewer hunting for a function in a file the change does not contain. Unknown files are dropped and counted in the log; a genuine gap alongside an invented one still renders. `risk` is validated against its enum rather than interpolated raw.

**`/changelog` and `/release` re-announced work that had already shipped**
- `_fetch_commits_since_tag()` fetched the latest tag and the last twenty commits and returned both — using the tag only to interpolate into the prompt. Nothing filtered the commits, so every `/changelog` described commits already released in that tag, and its "No new commits since `<tag>`" branch was unreachable. `/release` had the same bug independently, because it duplicated the fetch instead of calling the shared helper.
- Both stop at the tag's commit now, via one pure `commits_since()` helper. A tag older than the fetched page is treated as not visible rather than as empty, so the commits in hand are still reported. With nothing new, neither command spends an LLM call, and `/changelog`'s empty message names the tag instead of claiming the repository has no commits.

**A word where a number was expected threw away a finished CI analysis**
- `cmd_ci` formatted its confidence with `int(float(...))`. A model answering `"confidence": "high"` raised `ValueError` *after* a good root cause, fix and prevention had been produced, and the blanket handler replaced all of it with "CI Analysis Failed". The line is omitted when the value is not a number — rather than losing the analysis, and rather than printing a percentage the model never gave. Same fix in `app/mcp/handlers.py`, which had the same expression.

**A provider misconfiguration was handled as an outage, and hidden by it**
- Groq answers a retired model id with `404`. That fell through to `raise_for_status()` and was recorded as a **circuit-breaker failure**, so three requests opened the breaker on the 70b provider and five more opened it on the 8b fallback. The router then reported `all_providers_down` — sending a maintainer to check provider status when the fix was one environment variable.
- A breaker exists to stop hammering a service that *might* recover. A model that does not exist, and a key that is not valid, will not recover on their own, so opening the breaker only replaces a precise error with a vague one. `401`, `403` and `404` are now classified as configuration faults: reported with the model id and the variable to change, and the breaker is left alone. A `5xx` still opens it, which is what it is for.
- The fault is remembered rather than only logged, because it is discovered on a webhook thread and needs to be readable from `/health` on a different request. `/health` now reports `llm_models` and `llm_configuration_error`, and returns status **`misconfigured`** rather than `degraded` — "degraded" reads as something that may pass on its own, and this will not.
- The user-facing degraded message changes too: `safe_ask` no longer says "providers are busy, try again shortly" when nothing is busy and waiting cannot help. It says what is misconfigured.
- The default model ids are now named constants in `app/ai/router.py`, imported by both `/health` and the eval preflight rather than copied into each. A check that validates a different model than the one in use reports success for a configuration that cannot work — which is how this survived.

**The gate that watches the gate reported a tick while it was red**
- `eval-freshness` exists to notice when review quality stops being measured. It read only the last eval run's *timestamp*, so through four consecutive nights of the suite failing it printed **"✅ eval gate is running"** — true, and useless. A gate that runs and fails measures exactly as much as one that never runs, and the green tick actively argued against looking. It reads the run's `conclusion` now, and the healthy line claims *passing*, not merely running.

**The badge could advertise a green count for a red run**
- The badge job pipes `pytest` into `tee` and greps the pass count out. Without `pipefail` a failing pytest exits 0 through the pipe, and the grep reads `2090 passed` straight out of `3 failed, 2090 passed`. It depends on the test job, but it **re-runs the suite itself**, so its own run can fail independently — which is not hypothetical, since a random-order flake did exactly that this week. `pipefail` is set and a run reporting failures is refused.

**The fallback provider had the same permanent-fault bug as the primary**
- `gemini.py` recorded a breaker failure on `400`, and `401`/`403`/`404` fell through `raise_for_status()` into the generic handler which recorded one too. That is the worse place for it: the fallback is what the router reaches for when the primary is already broken, so a misconfigured fallback turns a single-provider fault into "all providers down". The classification now lives in `providers/base.py` and both providers use it, reading the provider's own error code — Google answers an invalid key with `400` and `API_KEY_INVALID` rather than `401`, so the status alone misclassifies it.
- A pre-existing test asserted `record_failure` **was** called on a 400. It encoded the defect instead of catching it, and has been corrected with the reasoning recorded.
- **Gemini's model id was hardcoded**, so when the provider retires it — exactly what just happened to this deployment's Groq models — the only fix would be a code change and a deploy. `LLM_GEMINI_MODEL` overrides it now, read per call, and every response names the model actually used including the paths that return before any HTTP call.

**The nightly report opened a new issue every night**
- The report step looked up its existing issue with `gh issue list --label evals`, and that label had never been created: `gh issue create --label evals` fails with `could not add label: 'evals' not found` and falls back to the unlabelled create, so no issue ever carried it. A filter on a label nothing has matches nothing, so the lookup was always empty and every run opened a fresh issue — **#86, #88, #89 and #90 in four nights**, which is precisely what reusing one issue was written to prevent. A comment in that same step claimed the reuse worked; nothing checked it.
- The lookup now matches on the title prefix that all three failure causes share, so it needs no label and no search index. The label is still created, best-effort, so the reports stay filterable — but the reuse no longer depends on that succeeding. The existing issue is retitled to the current cause as well, since an issue still reading "are failing" when the run now fails for a missing model points the reader at the wrong thing.
- Tests assert all of it, including that every title the step can set shares the prefix the lookup matches on — otherwise adding a fourth cause silently reopens the same hole.

**Root cause: the provider told us how long to wait, and the code threw it away**
- Everything above this entry treated the rate limit as something to *report* better. It was something to *avoid*. On a 429 the provider sends `Retry-After` — the code parsed it, recorded a **circuit-breaker failure**, and returned without ever waiting. The router then fell back to the other Groq tier, **which shares the same account limit**, so that failed too: three failures opened the breaker on `groq_70b`, five more on `groq_8b`, and the router reported "all providers down".
- A 429 is the provider working correctly and asking us to slow down. It is not the provider being unhealthy, and conflating the two is what turned a two-second pause into a total outage — in the eval run, and in production for any burst of webhooks.
- A short delay is now waited out and the request retried once, and **a throttle we waited out is not counted against the breaker**. Still throttled after waiting means the account really is saturated, so that does count. Delays beyond `LLM_MAX_THROTTLE_WAIT_SECONDS` (default 10s) are reported rather than waited for, because holding a shared worker thread for a minute is worse than failing one request.
- Demonstrated on the exact sequence that broke the eval — provider says "retry after 6s", then answers:

  | | breaker failures | result |
  |---|---|---|
  | before | 1 | `RATE_LIMIT:6` |
  | after | 0 | the answer |

- This makes the eval pacing added above a second line of defence rather than the fix.

**A rate-limited run reported a pass rate it had not measured**
- With working models the suite finally ran: **all six `/fix` cases scored 1.0**. Then it tripped the provider's rate limit, both circuit breakers opened, and the five review cases received empty output — each scored **0.0 as a quality failure**. `pass_rate=0.545` on a run that never scored a single review case.
- Same defect as reporting a retired model id as a regression: an infrastructure fault written into a number people read as a statement about the prompts. The suite fires every case back to back, which fitted under the old small model's allowance and does not under a larger one.
- Three changes. It **paces** itself (`EVAL_CASE_DELAY_SECONDS`, default 3s) so the limit is not hit; it **retries** a case once after a backoff when the provider returns nothing; and a case still unanswered is reported as **blocked** and excluded from the score, with exit `4` and its own issue title — the pass-rate is withheld rather than published as a quality claim.
- A second, quieter bug surfaced alongside it: both case handlers `continue`d **before** `_print_case`, so a case that raised was counted in the summary and never printed. The run showed two `FAIL` lines above a summary listing five failed cases, and the three silent ones were the actual story. Exception cases are printed now.
- Two closures captured loop variables (`case`, `pr`, `files`, `cfg`, `captured`). Harmless while the call is immediate, and silently wrong for every case but the last the moment it is not. Bound explicitly.

**The retired models are replaced — with ids the provider actually serves**
- The nightly eval on 2026-08-28 ran the new preflight and printed the provider's own model list. It contains **no Llama chat model at all**: `llama-3.3-70b-versatile` and `llama-3.1-8b-instant` are gone, and what remains are the gpt-oss and qwen families plus Groq's compound systems. The defaults are now `openai/gpt-oss-120b` and `openai/gpt-oss-20b` — read off that list, not guessed.
- **A trap in the way**: `provider_key` chose the budget, the circuit breaker and the quality tier by looking for `"70b"` or `"versatile"` in the model id. That worked only while both models happened to be Llama. Neither replacement matches, so both providers would have collapsed onto `groq_8b` — primary and fallback sharing **one circuit breaker**, so a primary failure opens the breaker on the fallback that exists to cover it. The router passes the tier explicitly now; inference remains only for callers that do not say.
- `.ai-repo-manager.yml` shipped an `ai:` section with `primary_model` and `fallback_model` that **nothing reads** — `app/core/config.py` says so in as many words, having moved them to the environment and left the keys behind. When the models were retired, that file is the first place an operator would edit, and editing it would have done nothing. Removed, with a pointer to the environment variables that are real.
- A test pins the defaults against the list the provider returned, so an edit back to a retired id fails in CI rather than in production. The eval fixture now derives its "available" ids from the router instead of hardcoding them — it had been asserting success for a configuration the router no longer requested.

**The eval gate blamed the prompts for a provider outage**
- The suite's first scheduled run returned a 0.0 pass rate and filed an issue reading "review quality has regressed". The actual cause was a `404` from Groq for a retired model id: every request failed, so all eleven cases scored zero on "no code fence" because there was no output at all. The whole run took 0.6 seconds. Eleven failing cases described a prompt problem that did not exist, and the real fix was one environment variable.
- Same defect class as reporting a missing API key as a quality drop, which this workflow already handled: a diagnosis pointing at the wrong half of the system costs more time than no diagnosis.
- `evals/run.py` now checks the configured model ids against the provider's own model list before spending any quota, and exits `3` — distinct from `1`, "the bot answered and answered badly" — when none of them exist. The message names the missing ids, lists what the provider currently serves, and says plainly that **the live bot is failing the same way for every AI command**, since it calls the same ids. The workflow branches on that code so the issue it files says which of the two happened.
- The check never raises and never blocks on its own failure: an unreachable or unreadable model list runs the suite anyway, because the suite is the real measurement and refusing to run it over an inconclusive probe would be the worse failure. A rejected key is reported as a key problem rather than a missing model. One missing model out of two warns and continues, since one working model is still worth measuring.
- A test asserts the ids the check validates are the ids `app/ai/router.py` actually calls — otherwise the check could quietly validate a model nothing uses.

---

### V7.2.0 — 2026-08-20

Full-codebase audit. The theme is features that were wired, tested, and shipped — and then silently did nothing in production.

**Seven commands were dead in the field**
- `check_command_permission()` treated *every* non-200 from GitHub's collaborator API as "this user has no permission". A 403 (the App lacks the `members` scope), a 5xx, or a dropped connection all cached `"none"` for an hour, so `/autofix`, `/apply`, `/merge`, `/rollback`, `/release`, `/ignore` and `/secfull` refused to run for the repository owner and blamed the *user's* access in the reply. Transport and authorization failures now return an `unknown` sentinel that is **never cached** and produces a reply naming the App installation as the suspect. A denial also costs one API call now instead of two.
- Notifications were off by default. `notifications.slack` and `notifications.discord` defaulted to `False`, so a correctly configured `SLACK_WEBHOOK_URL` delivered nothing. The tests passed because they patched the `SLACK_ENABLED` / `DISCORD_ENABLED` module constants — which is precisely why nobody noticed. Those constants were read once at import, so setting the env var after import had no effect either; they are call-time functions now, and Slack gained the rich-block sender Discord already had.
- `/notify` reported success for channels it had never contacted. It now sends per channel and reports delivered-vs-configured truthfully, including "configured but unreachable".

**`/rollback` could not roll back**
- The pre-rollback safety snapshot's return value was discarded, so a failed snapshot still let the rollback proceed with no way back. It now aborts.
- Undo ran **oldest-first**. Reverting action 1 before action 5 is not an undo; the order is now newest-first (LIFO), and an action type the handler does not recognise is reported as failed instead of counted as reverted.
- Four handlers crashed on real payload shapes: a null `user` on a ghosted comment, a null `patch` on a binary file, a null `body`, and a missing `filename`. All GitHub reads in `snapshot.py` are now shape-guarded.

**Scanner accuracy — no false positives, no silent misses**
- The dependency scanner matched versions by regex prefix, so `flask 3.10.0` matched the `3.1.x` advisory and `requests 2.30.0` matched `2.3.x`. Replaced with real version-range comparison. Findings report the *affected range*, not a "fixed in" version — the range ends are series boundaries, and printing `flask>=4.0.0` would be advertising a release that does not exist.
- Several secret patterns were mathematically unable to fire: a flat Shannon-entropy floor rejects short high-quality tokens because entropy is bounded by `log2(length)`. The gate is now a normalized ratio against that ceiling plus a distinct-character floor, and the Slack patterns were widened to the lengths Slack actually issues. Structural non-secrets (UUIDs, hashes, base64 blobs in lockfiles) are excluded explicitly rather than by luck.
- Detection turned out to be *probabilistic* — a randomly generated key passes or fails depending on the characters it happens to draw. The accuracy tests are statistical now, with thresholds set from a measured 5000-sample distribution instead of a lucky seed.
- `/security` scanned the base branch instead of the PR head, so it reported on code the PR had already changed.

**New: see the codebase, not a diagram**
- `app/intelligence/codegraph.py` extracts a real import graph with the `ast` module — top-level vs. runtime edges, iterative Tarjan cycle detection, orphan and hotspot detection — and `/graph` renders it as a force-directed graph in canvas, no CDN and no external asset.
- The graph found its own first bug: a five-module import cycle in `app/handlers/comments/`. Broken via a deferred-delegation shim; the repo now reports **zero cycles**, and CI fails if a new one appears.

**New: the bot writes on push**
- Professional commit-message suggestions on push (one LLM call, capped at five commits, merge/revert skipped, SHA-keyed dedup that fails closed).
- README managed regions between `<!-- autopilot:NAME:start -->` markers, regenerated as the project changes and delivered by pull request only — never a direct push to the default branch. Region replacement slices the string rather than using `re.sub`, so a `\g<1>` in generated content cannot corrupt the file.

**`/autofix`'s path guard could be walked around with `./`**
- `/autofix` opens a PR that rewrites a file, and the path comes from the model's `target_file` — derived from an issue body, which is attacker-controlled on a public repo. `BLOCKED_PATHS` and `BLOCKED_PREFIXES` are the only thing keeping it away from `server.py`, `requirements.txt`, the CI workflows and `app/core/authorization.py`, **the module that decides who may run destructive commands at all**.
- Those lists are exact strings and prefixes, so they only work if the path being tested is spelled the way they are. **Seven of fifteen probe paths walked straight through** — `./server.py`, `./requirements.txt`, `./pyproject.toml`, `./setup.py`, `app/core/./config.py`, `app//core//config.py`, `./app/core/authorization.py`. GitHub's Contents API resolves every one to the protected file, and `target` went verbatim into the `PUT`: the guard checked one spelling and the write used another.
- Fixed by normalising once, at the top, and using that spelling for every later decision *and* the write. `_block_reason` normalises identically, so the two can never disagree about which path they are judging. The tests generate their respelling variants **from the blocklists themselves**, so a path added tomorrow is covered without anyone remembering to add cases.

**The secret scanner reported placeholders as leaks**
- Run against **this repository's own source** it produced eight findings, every one a placeholder — including four `CRITICAL` "private key" hits on `app/security/enhanced_secrets.py`, where the matched text was the regex that *detects* private keys. A scanner that reports its own ruleset as a leak is not one anyone reads twice. It is now **zero**, with every real credential shape still firing.
- Three separate causes. `FALSE_POSITIVE_FILE_PATTERNS` contained `/tests/` **with a leading slash**, and GitHub reports repo-relative paths — so `tests/conftest.py` never matched and the exclusion had never worked for the commonest layout there is. The placeholder word list was five words and missed `replace`, `dummy`, `sample`, `not_real`, `${…}` and `{{ … }}`. And a PEM *header* matched on its own, when what makes a private key a leak is the key **material**.
- The material check looks at the following lines as well as the rest of the current one, because a real key is base64 across many lines — requiring the body on the same line would have missed every genuine multi-line leak, which is far worse than the noise it removes.

**Ollama earns its place: a local triage gate**
- The provider was reachable only through `LLM_LOCAL_ONLY` and `LLM_PREFER_LOCAL` — two all-or-nothing switches that route *everything* local. Neither is set in a normal deployment, so the integration existed and did nothing. As a **gatekeeper** it fits: a local call costs nothing, so it is affordable to ask about every diff, and *"is there anything here worth reviewing"* is a far easier question than reviewing. Version bumps, lockfile churn, formatting and comment edits now skip the cloud entirely.
- **It fails open, always.** Unreachable, slow, circuit open, empty answer, rambling answer, both words at once — every one of those means "review it", identical to having no gate. A gate that failed closed would silently stop reviewing pull requests while every test still passed, which is the exact failure this codebase has spent its history removing. There is deliberately no setting that makes it strict, and a test asserts only one code path in the whole function can skip a review.
- Inert unless `OLLAMA_HOST` is set, so nothing changes for anyone who does not want it.

**Webhook hardening — the only endpoint the internet is meant to reach**
- **An unauthenticated 30 MB request allocated 62 MB before being rejected.** `verify_webhook` checks `len(request.data)`, which cannot run until the whole body has been materialised — and the size check is *step one*, so no signature was needed to trigger it. A handful of concurrent requests exhausts a 512 MB instance. Werkzeug now refuses the body against the stream: the same request peaks at **0.2 MB**. The explicit length check stays as defence in depth for a chunked request that declares no `Content-Length`.
- **X-Forwarded-For was trusted whenever present.** With a proxy in front that is correct; with no proxy the entire header is attacker-supplied, so a flood could pick a fresh rate-limit bucket on every single request. How much of the chain is trustworthy is a property of the *deployment*, so it is now `TRUSTED_PROXY_HOPS` — default `1`, which is exactly Render's shape and changes nothing for the standard install. The module's own docstring had claimed spoofing was fixed; it was fixed for Render and nowhere else.
- `[]`, `"str"` and `123` are all valid JSON and none of them has `.get()`. A non-object payload raised `AttributeError` and surfaced as a 500 — an internal error for what is really a malformed request.

**The code review silently dropped findings when GitHub rejected them**
- A finding that anchors to a diff line is deliberately left **out** of the per-file markdown, which renders *"All findings posted as inline comments"* in its place. When the Reviews API returns 422 — a line it considers non-commentable, an outdated diff, a force-pushed head — `_post_inline_review` builds recovery markdown and returns it. **The caller discarded the return value**, so the finding existed in neither place and the sticky report asserted it had been posted as an inline comment that did not exist.
- There was already a test called `test_reviews_api_rejection_does_not_lose_findings`. It passed, because its harness dropped the return value the same way production did — it tested the function, not the wiring. Both are fixed, and a third test now asserts the caller reads the value.
- Found by `vulture`, which flagged the ignored `review_body` parameter next door. Of its six findings, five were false positives (signal-handler arguments, and a name used only inside a string annotation) — worth stating, because the tool's value here was one true positive that led to a different bug entirely.

**Performance: profiled, not guessed**
- The webhook path is 0.57 ms/request, so local CPU was never the bottleneck — but the profile found that **two `logging.warning` calls fired on every single event** when Redis was unavailable, and that was ~40% of the handler's own time. "Redis is unavailable" does not become more true the four-thousandth time it is logged; it becomes less readable, and it buries the warnings that are about one specific event. Both are logged on the *transition* now, in each direction, so an operator still learns when it starts and when it recovers.
- `_is_duplicate_local` filtered all 2000 dedup entries on every event to expire the handful that had aged out. It is an `OrderedDict` written in time order, so the oldest key is always first — popping from the front until the head is live is **2.2× faster** (measured: 418 µs → 186 µs) and drops the O(n)-per-event term entirely.
- The in-memory IP rate limiter **never freed an address**. The old code tried to delete empty windows but appended the current timestamp *before* testing for emptiness, so the window was never empty and the delete branch was unreachable — a comment describing a fix that could not fire, and one dict entry per source address forever on a public endpoint. It also appended while *over* the limit, so a flooding IP grew its own window for a full minute: the limiter paying for the flood it was refusing.
- `_perm_cache` and `_config_cache` checked their TTL **on read only**, so an entry for a user who never came back was invalid but never freed — one entry per `(repo, user)` pair, forever, in a process meant to run for weeks on 512 MB. Checking a TTL is not the same as honouring it. Both prune on write now, amortised so the sweep is not paid per request.
- That leak existed because `invalidate_permission_cache()` and `invalidate_config_cache()` had **zero callers**. They now have a real one: a push that edits `.ai-repo-manager.yml` drops both caches for that repo — the config one because it is stale, and the permission one because `commands.permissions.maintainer_only` lives in that same file. A maintainer fixing their config previously waited up to five minutes to learn whether the fix worked, which is long enough to conclude it had not and change something else.

**Licence declarations disagreed with each other**
- `plugin.json` and `marketplace.json` both said `MIT` while `pyproject.toml`, the README and the `LICENSE` files said `MIT OR Apache-2.0`; `mcp-manifest.json` declared nothing at all. Understating the grant is the harmless direction, but a licence that disagrees with itself is worse than none — someone reads the manifest, adopts under the narrower terms, and never learns the broader grant exists. All four now agree, pinned by a test that also checks both licence files actually ship.

**The licence scanner was wrong about three quarters of this repo's own dependencies**
- It read PyPI's `info.license` and nothing else. **Six of this repository's eight direct dependencies leave that field empty** — Flask, redis, gunicorn, cryptography, PyJWT and structlog all declare their licence in `license_expression` (PEP 639) or in trove classifiers — so all six were reported as "unknown", i.e. as something a maintainer must go and check. A scanner that is wrong about three quarters of a normal requirements file teaches people to skim past it. All three metadata sources are now read in order of authority, and the fixtures in the tests are the real payloads those packages publish, not shapes invented to make the parser pass.
- Matching was by substring, which got dual licences backwards: `"MIT" in "MIT AND GPL-3.0"` is true, so a package that genuinely imposes the GPL was reported safe — a false **negative** in the one direction that costs someone a licence violation. Expressions are parsed now: `OR` takes the most permissive branch (the consumer picks), `AND` the most restrictive (all apply). The first version of that parser split on `OR` without respecting parentheses and called `GPL-3.0 AND (MIT OR Apache-2.0)` safe; a test caught it, not a re-read.
- "Could not check" is now separate from "no licence declared". A private index, a git dependency or a network blip is not evidence of a licence problem, and reporting it as one is the false positive that makes the whole section ignorable.

**CI: measured, then cut**
- The three test legs each booted a Redis service container (~19s of startup apiece) that **nothing connected to** — `conftest.py` installs an in-process fake and its autouse fixture forces `REDIS_URL=""`, and there are zero tests marked `integration`, which is what the service existed for. Removed, with a note to give integration tests their own job rather than re-attaching it to the unit matrix.
- Coverage instrumentation costs 49% on this suite (measured: 23.2s → 34.6s). Only the 3.11 leg uploads a report, so the other two were paying it for a file nothing reads. The floor is still enforced, on the leg that measures it.
- The matrix no longer waits on lint: lint takes ~10s and the matrix spends longer than that on setup, so the gate delayed every green run by about what it saved on a red one.
- `-v` in `addopts` was also measured, at 22.7s vs 23.5s for `-q` — inside the noise, so it was left alone rather than changed on a hunch. The `integration`/`e2e` markers CI filters on are now registered, so `--strict-markers` catches a typo that would otherwise silently exclude nothing.

**Visualization is tested against the real payload, and rendered**
- `graphview.py` reported "100% coverage" on three statements, because the page is one string constant — a meaningless number. The gap that mattered was the contract between `codegraph.py` (which writes the JSON) and the page's JavaScript (which reads it): a rename on the Python side produces an **empty canvas, not an exception**. Tests now derive the field names the shipped page dereferences and assert the generator emits every one, plus that no edge endpoint dangles and the payload stays small enough for an O(n²) layout to animate.
- Verified by actually rendering it in headless Chromium against the live endpoint: 72,480 pixels painted, all eight layers in the legend with correct counts, hotspots populated, and zero external requests — the self-contained claim confirmed rather than asserted.

**User content could close its own prompt delimiter**
- The README advertises *"input sanitization + delimiter-wrapped user content"* as this app's prompt-injection defence. The sanitization half worked; the delimiter half did not. `wrap_user_content()` interpolated attacker-controlled text between `<PR_BODY>` and `</PR_BODY>` **without checking whether that text contained `</PR_BODY>` itself** — so a PR body could close the block early and land its own instructions *outside* the delimiters, where the model reads them as system text rather than as data. `sanitize_user_input()` never caught it: its XML patterns cover `<system>` and `</instructions>`, not the label names the module invents for itself.
- Worst on the PR path, where the body is written by whoever opened the pull request — an outside contributor could aim it at the risk assessment that decides whether a PR is safe to auto-merge. Reproduced end-to-end before fixing, and the test asserts on what escapes the block rather than on the presence of a string.
- Delimiter-shaped sequences are now escaped rather than deleted, so a legitimate `<TODO>` in a diff survives as `&lt;TODO&gt;` instead of vanishing — a scanner that silently eats content is its own bug. The escaping lives in `wrap_user_content`, **not** in `sanitize_user_input`: the router sanitizes the fully assembled prompt, which by then legitimately contains these delimiters, so defanging at that layer would destroy the markers it exists to protect.

**The memory index was a list used as a set**
- `_index_repo()` deduplicated by reading the entire index back on **every memory write** — O(n) in the number of repos, on the hottest path in the module whose own docstring says that complexity was removed from `remember()`. It was also not atomic: two concurrent writers for a new repo both saw "absent" and both pushed it. Now a Redis set: O(1), atomic, no duplicates, with the pre-7.2.0 list migrated on first read under a new key (reading a set with `LRANGE` raises `WRONGTYPE`, so changing the type in place would have broken every running worker until it restarted).
- `clear(repo)` dropped the memory list and the dedup hash but left the repo in the index, so `known_repos()` kept reporting a repo with nothing in it and the backup carried an empty record for it forever.

**Five more LLM fields requested, validated, and thrown away**
- A systematic sweep of `validator.py` against every reader in the codebase found that `pr_type` and `labels` (PR analysis) and `verdict`, `positives` and `refactor_opportunity` (code review) were sanitised and consumed by nothing. PRs are never labelled at all — only issues are — so `labels` had no destination even in principle. `verdict` duplicated `summary` under a comment claiming `app/mcp/handlers.py` and `evals/` read it; **neither ever did**. All five removed; `verdict` is still accepted as an *input* alias, which is the half that fixed the original blank-summary bug.
- This is the same defect the repo has shipped four times (`improved_title`, `verdict`/`summary`, `time_estimate`, `description`), and it was invisible every time because the validator's own tests pass — they assert the sanitising is correct, which says nothing about whether anyone consumes the result. `TestNoDeadValidatorFields` now checks the other half, so a field added without a reader fails the build.

**Six unguarded payload reads on the paths that matter most**
- `pr["user"]["login"]` in the PR handler and `issue["user"]["login"]` in the issue handler both run *before the EventLogger exists*. An issue or PR from a deleted account raised a `TypeError` that `server._run_handler`'s blanket handler swallowed, so the event vanished with a log line naming no cause. Also fixed: `/merge` read `pr["head"]["sha"]` and told the user "Merge failed" when a PR's source fork had been deleted, and the auto-merge guardrail raised on a change request from a deleted reviewer — turning "correctly blocked by a review" into a generic error.
- Guarded structurally rather than site-by-site: a test walks the AST for bare subscripts of `user`/`head`/`base`/`patch`, verified against the pre-fix tree to confirm it catches all six rather than passing vacuously.

**Durability and the quality gate — the two things nothing was watching**
- Memory backup now runs itself, every 15 days. The encrypted export existed and was correct; nothing invoked it, so a free-tier Redis wipe still lost every learned fact. **Export is scheduled, restore is not**: exporting writes ciphertext elsewhere, restoring *overwrites live memory*, so restore runs at boot and only when memory is empty — non-destructive by construction rather than by being careful about when it is called. If it cannot prove memory is empty, it does not restore. A test asserts the maintenance module cannot so much as name `restore_from_github`.
- **The schedule is a due time in Redis, not a `sleep()`.** This runs on a free tier that restarts on deploy and on idle, and every restart puts a `sleep(15 days)` back to zero — the timer would never have fired once. The due time survives restarts, is advanced *before* the work starts (so a pass that dies halfway costs one cycle instead of retrying every hour forever), and is claimed with `SET NX` so one of N gunicorn workers runs it rather than all of them.
- The same pass runs a **full security scan of every repository the app has seen**. That needed something new: an installation id arrives only on a webhook and nothing persisted it, so anything running on a schedule had no credential for any repository at all. `app/core/installations.py` is a small repo → installation-id registry, refreshed per event and expiring on its own; only the id is stored, never a token.
- The eval suite — the only check that can see the bot getting *worse* at reviewing code — failed loudly on a missing `GROQ_API_KEY`, but then filed an issue saying quality had regressed. That sends a maintainer to diff prompts and model versions when the fix is one repository secret; the two failures are now reported as the different things they are. A `push`-triggered CI job also reports when the nightly evals last ran, because GitHub disables scheduled workflows after 60 days of repository inactivity and a cron that stopped firing produces no failure and no issue.

**The PR description the bot generated but never wrote**
- The PR analysis prompt asks for a structured `## Summary / ## Changes / ## Testing` body, `validate_pr_analysis()` sanitises it to 5000 characters, `pull_requests.auto_fill_description` is documented as "Fills empty PR descriptions" and defaults to true, and `check_pr_description_update()` decides whether it is allowed — and **no code path ever wrote it**. Every PR analysis since the feature was written has been paying for a field it discarded. Same bug class as v7.0.0's `time_estimate`. Title and body now go in one PATCH, because GitHub emits a `pull_request.edited` webhook per write and this bot listens to those.
- The prelaunch "every config key is read" audit passed this, because the key *was* read — inside a function nothing called. That check is now generalised: every config-reading guardrail must be reachable from outside its own module. Verified by reverting the fix and watching it fail.
- `_analyze_pr` also subscripted `pr["user"]["login"]`, `pr["base"]["ref"]` and `pr["head"]["ref"]` directly. A PR from a deleted fork has a null `head` and one from a deleted account has a null `user`; either raised inside the function that decides the PR's risk level, losing the whole review.

**Hygiene, testing and CI**
- `app/handlers/pull_request.py` split into a package (classify / analysis / review / gaps / report); routing policy extracted from the LLM router; `/runtests` and `/notify` moved out of `publisher.py`, which had grown past the repo's own 600-line guard.
- Two existing tests were asserting on patch targets the code never resolved — they had been passing without testing anything. Two hardcoded MCP tool counts now derive from the registry, with handler↔catalog symmetry assertions.
- `record_latency()` had no callers, so `/health` and the health endpoint reported a 0% error rate no matter what the providers did. Wired into the circuit breaker and router.
- The dependency-free `Codebase map` CI job broke on a third-party import reached through a package `__init__`. The command registry moved to a pure-stdlib `app/core/commands.py`, and five subprocess tests now fail if any third-party import creeps back into that path.
- **Six unreachable modules resolved, none left.** `app/security/secrets.py` removed (superseded by `enhanced_secrets`). `app/security/licenses.py` — a complete copyleft-compliance scanner with green tests that nothing had ever imported, so the bot had never once reported a restrictive licence — is now part of `/secfull`, bounded to 20 packages and a 20-second budget, and omits packages it did not reach rather than reporting them as "unknown". `app/core/memory_backup.py` gained the operator CLI its documentation had been describing as `python -c` one-liners. `app/core/cache.py` was **deleted rather than wired**: every read it could have served either feeds a guardrail (`archived`, where a stale answer is precisely the bug v7.1.1 fixed) or picks a branch to write to (`default_branch`, where a stale answer targets the wrong ref) — and `load_config` already caches the one hot read that is safe to cache. Fixing bugs in unreachable code does not make it earn its place.
- Tests 1054 → 1855, coverage 79% → 84%, orphan modules 6 → **0**, import cycles 1 → **0**. Both are now CI gates rather than reports.

**`Retry-After` was parsed with a bare `int()` in three places**
- RFC 9110 allows this header to carry an HTTP-date (`Wed, 21 Oct 2015 07:28:00 GMT`) instead of a delay in seconds, and Groq sends *fractional* seconds (`7.66`). `int()` raises `ValueError` on both.
- In the GitHub client's **429** branch that `ValueError` was not caught at all. Every caller catches `GitHubError`, so a primary rate limit escaped as an unhandled exception rather than a rate-limit signal.
- In the **secondary** rate-limit branch it *was* caught — by the branch's own `except Exception`, which downgraded a transient, retryable limit into a permanent-looking `403 Forbidden`, discarding `retry_after` and the `GitHubSecondaryRateLimitError` type that `server.py` uses to decide "drop this event and let GitHub redeliver it".
- In the Groq provider it tripped the circuit breaker with the wrong failure reason, on the header shape Groq actually sends.
- All three now share `app/core/retry_after.py`, which parses delay-seconds and HTTP-dates, rounds fractional delays *up* so the wait is never shorter than asked, clamps absurd values, and is total — it never raises, and falls back to the caller's default on anything it cannot read. The regression tests were confirmed to fail against the previous code before the fix landed.

**Two commands were documented as gated and were not**
- `/runtests` and `/notify` were listed as maintainer-only in the README — they had been described that way since before either had a gate — and neither appeared in `RESTRICTED_COMMANDS`. Any commenter could run them. On a public repository that means anyone can dispatch CI runs against the owner's Actions minutes, or push messages into the team's Slack and Discord, as often as they care to comment.
- Neither reads or writes code, so the exposure was never disclosure; it was that the cost landed on someone who never agreed to it. Both are gated now, which makes the behaviour match what every user had already been told. Verified in both directions: pre-fix a stranger was allowed, post-fix a stranger and a read-only collaborator are denied, a maintainer still runs them, and a failed permission check fails closed like every other gated command.
- Found by the new documentation gate, on its first run — which is the argument for having one.

**A full command reference, checked against the code**
- `docs/COMMANDS.md` documents all 27 commands: syntax, arguments, whether each works on an issue or only a pull request, the access level, and what it returns. Written from the dispatcher and the handler docstrings rather than from memory. The README keeps its summary table and links to it.
- `tests/test_commands_doc.py` fails the build when the two disagree: a command in the registry but not in the reference, a command documented but not in the registry, or an access level claimed in the docs that the code does not enforce. Documentation drifts silently — an undocumented command reads to a user as one that does not exist, and a wrong permission claim sends a maintainer hunting a bug that is not there.

**A lost response duplicated the write it was retrying**
- The GitHub session listed `POST`, `PUT`, `PATCH` and `DELETE` in its retry `allowed_methods` alongside `GET`. A 502/503/504 from GitHub's edge means the gateway could not return an answer — **not** that GitHub failed to act. A comment POST that reached GitHub and lost its response on the way back was replayed, and this bot writes comments on every push. Measured against a local server that always answers 502: the old policy sent the same POST **four times**; the new one sends it once.
- Retries are now confined to `GET`/`HEAD`/`OPTIONS`. Connection errors are still retried for every method, writes included, because those are raised before the request is established and nothing can have been processed. Read timeouts are no longer retried for writes — urllib3 gates those on the same set, which is exactly the distinction wanted, since a read timeout happens *after* the request was sent.

**Three deployment settings failed quietly, and now say so**
- `TRUSTED_PROXY_HOPS`, the encrypted memory backup, and the local triage gate are each silently optional. Unset, they degrade the bot with no error at all: rate limiting stops being per-client, everything learned about a repository is lost on restart, and every trivial event is billed to a hosted model.
- `/setup/doctor` now reports all three, and reports them **without needing a repository or a working token** — which is exactly when they matter most. A diagnostic that requires the working configuration you are trying to diagnose is not much of a diagnostic.
- The proxy check is evidence-based rather than assumed, in keeping with the rest of that endpoint: the webhook path records the length of the X-Forwarded-For chains it actually sees, and the doctor compares them against the configured hop count. Both failure directions are silent and both are now named — too high and every request falls back to `remote_addr` so the whole deployment shares one rate-limit bucket; too low and the entry being trusted was written by the client rather than a proxy. It was previously logged at DEBUG. The counters are deliberately lock-free: they are a diagnostic on the busiest path in the process, and a racing increment loses a count rather than corrupting one. Measured at 1.36 µs per call.
- Partial backup configuration is called out as its own warning rather than folded into "off". Key set but no repository is the worst of the three states: it looks configured and keeps nothing. A test asserts no secret value ever appears in the report.

**A placeholder word inside real key material dropped the secret — again**
- The whole-word fix earlier in this release stopped placeholder words matching when *buried inside* a token. It did not cover the other direction: a generated credential contains separators of its own, and the fragments between them are whole words in exactly that sense. CI generated `WlI3_DYSTkQuU2TWezrdcA-xxx_2GcmZ3E6O` — a real Docker Hub PAT that drew `xxx` between two separators — and the scanner silently dropped it.
- Both word paths are now guarded by `_has_key_material()`: a placeholder word only counts when nothing *else* in the value looks like a secret. A human writing a stand-in writes only stand-in text, never a 14-character random string with one placeholder-shaped fragment in it. The long-literal branch stays unguarded on purpose — AWS's published `AKIAIOSFODNN7EXAMPLE` does not turn up by chance, so key material is no excuse for it.
- The deeper defect was the test, not the code. A 1-in-30,000 miss found by a 40-sample random loop is found by luck; it failed one CI run and would have passed the next twenty. Every placeholder word is now checked **by construction**, embedded as a token in an otherwise real credential, so the class is guarded deterministically rather than sampled. Verified at 72,000 generated credentials with zero misses, the exact CI-found string reproduced failing before the fix and passing after, and this repository's own source still scanning clean at zero.

### V7.1.1 — 2026-08-03

- Removed `notifications.on_health_degraded` and the `notify_health_degraded` / `notify_ci_failure` / `notify_stale_closed` functions. Nothing could trigger any of them — the periodic health monitor was deleted in v6.1.0 and there is no stale-issue sweep — so these were alerts the product advertised and could never send. The v7.1.0 "every config key is read" check passed them because the toggle was wired even though the feature was unreachable; the check is now stricter.
- `notify_all_providers_down` is wired rather than removed, at most once per 15-minute window. A total outage affects every command at once, so an un-deduplicated alert would page the operator dozens of times for a single incident.
- `check_archived_repo()` had zero callers, so the bot commented and reviewed on archived repositories, which are read-only by intent. Now checked in the PR and issue handlers.

### V7.1.0 — 2026-08-03

Pre-launch audit. The theme is configuration the product documented and then ignored.

- **Thirteen dead config keys wired or removed.** `bot.enabled` — the documented master kill switch — had zero callers, so setting it to `false` left the bot fully active. `commands.enabled` was never enforced. `auto_merge.allowed_risk_levels` was never consulted, so a user restricting auto-merge to low-risk PRs still had high-risk ones merged. Every `notifications.on_*` toggle was ignored. `ai.primary_model` and friends sat in repo config where nothing could read them — model choice is a deployment concern (the router is a process-wide singleton), so they are now `LLM_PRIMARY_MODEL` / `LLM_FALLBACK_MODEL` env vars.
- **`/ignore` is now maintainer-only.** It writes to persistent repo memory, which V7 injects into every later prompt, but it was ungated: any commenter on a public repo could poison the context all subsequent commands saw — stored prompt injection that outlives the comment.
- **Per-repo AI budget is enforced.** `check_repo_rate_limit()` and `increment_repo_usage()` existed with zero callers, so `REPO_DAILY_AI_LIMIT` did nothing and one busy repository could drain the whole free-tier quota.
- **Review targets code, not licence files.** The review budget is spent by file kind first, then change size. Previously files were taken in GitHub's alphabetical order, so a PR touching `LICENSE`/`CONTRIBUTING`/`MANIFEST` exhausted the budget before reaching a single source file — and then reported a coverage score for code it had never read.
- **The command registry is no longer duplicated.** It lived in four places and had already drifted; `ALL_COMMANDS` is now the only source, and an absent `commands.enabled` means "no restriction" rather than "everything off".
- Config is documented as read from the default branch, never a PR head — a trust boundary, since config decides who may merge. Pinned by a test so it is not "fixed" into a privilege-escalation hole.
- New `tests/test_prelaunch_audit.py` checks these as classes rather than cases: every config key must be read, every `Config` helper must have a caller, any command reaching `remember()` must be gated, every command must be documented, and versions must agree across all manifests.

### V7.0.0 — 2026-07-27

**Correctness — the bot no longer fabricates output**
- Unparseable model responses (`{"raw": ...}`) fail closed instead of falling through to validator defaults. A non-JSON response used to render as "Score: 7/10 — ✅ No issues found" for a review that never happened.
- `validate_code_review` returned the assessment as `verdict` while the renderer read `summary` — **every** code review shipped with a blank summary. Second occurrence of this bug class after `improved_title`/`suggested_title`.
- `critical` was missing from `VALID_PRIORITIES`, so every critical issue was silently relabelled `medium` (this repo's own security issue #76 carries `priority: medium`). Same for type `refactor` and complexity `epic`. `time_estimate` was requested and discarded, so the Est. Effort row could never render.
- Hallucination detection guarded `/fix` and nothing else — 29 of ~30 output paths were unchecked. All commands now route through `app/ai/guarded.py`, with a structural test so a new command cannot skip it.

**Noise — comment volume cut hard**
- One sticky comment per PR, edited in place, replacing four on open plus two per push.
- Secret scanning switched to `enhanced_secrets` (the "drop-in replacement with false-positive reduction" that `push.py` never actually used) with a critical/high severity floor.
- Dedup now **fails closed**. `_already_reported` returned `False` on Redis errors — meaning "file it" — and the key hashed the *set of pattern names*, so different finding mixes bypassed each other. Evidence: issues #47/#50/#52/#54/#55/#59/#60 opened inside 73 seconds.
- CI had no dedup at all: a 5-job matrix failure produced 5 AI analyses and 5 comments. Now one per commit SHA.
- Code review batched into one LLM call instead of one per file (~7 calls per PR open → ~3).

**Intelligence — the subsystems are actually connected**
- Repo memory had **no write path**: nothing in the application called `remember()`. Added at `/merge`, `/apply` and triage.
- Recall was opt-in and therefore inert in every cloud deployment. Now on by default with write-time redaction; `MEMORY_ALLOW_CLOUD=0` opts out.
- `ConfidenceGate` compared every threshold against the model's *self-reported* confidence — a number it invents. Replaced with computed signals (field completeness, hallucination check, diff-anchor rate), with the model's claim at the lowest weight. `_review_code` was also passed the gate and never called it.

**Security (#76)**
- Zero-width stripping, whitespace collapse, and fail-closed rejection for critical-severity patterns.
- `wrap_user_content` had **zero production callers** — every handler interpolated raw user text into prompts. Now wired into every prompt site. See [docs/security/prompt-injection.md](docs/security/prompt-injection.md).

**Tests:** 908 → 1017. New tests assert on *rendered output* rather than validator return values — the gap that let all four correctness bugs survive the previous suite.

### V6.3.0 — 2026-07-16
- **CI security gate actually gates**: `pip-audit` had a trailing `|| true`, so the "Security" job could never fail even though `release` depends on it. 17 real CVEs across `flask`, `requests`, `PyJWT`, and `cryptography` (used for JWT signing and the encrypted memory backup) had gone silently unpatched as a result — all bumped, `pip-audit` now clean and blocking.
- **Gemini token-tracking bug fixed**: `_track()` used `incr()` (+1 per call) instead of `incrby(tokens)` — the identical V4 bug already fixed in `groq.py` but missed in `gemini.py`. `/budget` data for Gemini has been meaningless since it shipped. Caught by new tests (`gemini.py` coverage 23% → 90%).
- **Silent-failure audit**: all 26 bare `except Exception: pass` blocks in `app/` now log at debug/warning, so Redis and GitHub API degradation is observable instead of invisible.
- **Dead code removed**: `app/ai/prompt_builder.py` (297 lines, zero callers, zero tests) — a duplicate of prompt construction handlers already do inline. `learning.py` itself is confirmed wired (`record_fix_accepted`, `record_autofix_merged`).
- Local dev checkout re-synced (was 3+ weeks behind `main`) and MCP registration re-verified live against the deployed server.

### V6.2.0 — 2026-07-11
- **Inline PR reviews**: findings now post as a real GitHub Review with line-anchored comments, snapped onto actual diff lines, with committable ```suggestion blocks for safe single-line fixes. Automatic fallback to the classic issue comment if the Reviews API rejects a payload — a mapping bug can never lose a review.
- **AI evals** ([evals/](evals/)): golden issues + PR diffs with planted bugs (SQL injection, hardcoded secret, N+1, path traversal, plus a clean-diff over-flagging check), pushed through the *real* production code paths and scored deterministically. Manual `Evals` workflow in Actions.
- **Model disclosure**: every bot comment states which model produced it. **Quality floor** (`LLM_QUALITY_FLOOR=high`): reviews/fixes refuse to run on a basic-tier model instead of silently degrading to 8B.
- **Learning loop finally wired** (shipped unit-tested-but-unused in V6.0): `/apply` and merging a bot autofix branch now record acceptance; future `/fix` prompts inject the learned repo conventions.
- **Command rate limit enforced during Redis outages** (was fail-open) via a bounded in-memory window. **MCP named API keys** (`MCP_API_KEYS=laptop:tok1,ci:tok2`) with per-client revocation and an attributable audit log. **Redis memory watermark** on `/health` (the 25MB free tier fails writes when full — now visible before it bites).
- Honesty pass: durability claim corrected (Redis-down fallback is best-effort and now says so), demo labeled as simulated, `/` endpoint no longer reports the pre-rename app name.

### V6.1.1 — 2026-07-10
- **Honest badges**: the "tests: N passing" badge is now generated by CI itself — a `badges` job counts the passes from a real run on `main` and publishes the number; it can no longer drift from reality. New **Server Health** badge backed by a scheduled production ping.
- **No more cold-start surprises**: keep-alive workflow pings production every 10 minutes (Render free tier sleeps at 15 min idle) and turns red + emails the owner if the server is actually down. README now states the ~50 s cold-start worst case explicitly.
- **Event-queue fixes** (PR #69): eliminated constant "Timeout reading from socket" log spam, fixed a `TypeError` crash in confidence-gated `pull_request` handling, and a deadlock in `get_redis_blocking()`.
- Docker cleanup: removed a stale ChromaDB/SQLite `mkdir` from the Dockerfile and unused `SCHEDULED_*` env vars from docker-compose (that cron handler was deleted in V6.1.0).

### V6.1.0 — 2026-07-05
- **Live-validated, not just mock-tested**: booted the real app and drove it — real HMAC-signed webhooks through the full dispatch pipeline, `LLM_LOCAL_ONLY` refusing a genuinely unreachable network target, a full memory → encrypted-backup → restore round trip with an explicit no-plaintext-in-ciphertext assertion. Two real bugs found and fixed during this process: a duplicate/ungated release workflow, and the secret scanner flagging its own test fixtures.
- **+84 tests** (732 → 816): full integration coverage for the webhook pipeline, the local-LLM privacy guarantee, the comment-dispatch entry point (all 25 commands' routing verified), the GitHub Security API reader, and Slack/Discord notifications. Coverage 65% → 75%.
- **Two dead files removed** (verified via grep, not assumed): the pre-router V4 LLM client and an unwired V3 cron handler.
- Documentation corrected to match reality: the testing guide referenced a test file that no longer existed and a CI config that didn't match `.github/workflows/ci.yml`; both rewritten from verified values.

### V6.0.0 — 2026-07-04
- **Durable Redis event queue** — webhooks survive restarts; bounded, at-least-once, dead-letter, thread-pool fallback
- **Fail-closed MCP auth** + constant-time token compares + installation allowlist
- **Local-LLM privacy mode** (Ollama) — code never leaves your infra
- **Private repo memory** — explainable ("knows why") + encrypted backup
- **Live ops dashboard** (`/dashboard`) and **Claude Code plugin + marketplace**
- **Observability** — boot warnings for missing auth tokens; silent optional-path failures now instrumented
- **Maintainability** — `mcp_server.py` split into `tools.py` / `handlers.py` / dispatch
- Version single source of truth; config cross-tenant leak fixed; dead code purged
- Pro README, logo, animated demo, MCP setup guide, [reliability audit](docs/architecture/reliability-audit.md) + [roadmap](docs/architecture/roadmap.md)

### V5.0.0
- `comments.py` → `comments/` package (5 focused modules)
- Redis connection pooling, secret scanning on all branches
- LLM circuit breakers with automatic failover
- MCP server for IDE integrations · per-repo YAML config

---
