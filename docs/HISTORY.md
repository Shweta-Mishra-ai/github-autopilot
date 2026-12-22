# Repository history: where every version is

The git history of this repository has two lines that share no commit. This
page says what each holds, where every release and every paper version is,
and what is checked so it does not happen again. Every number here was
computed from the repository on 2026-12-02; the commands are at the end.

## The two lines

| | Original line | Current `main` |
|---|---|---|
| Starts | `dda1230` "Initial commit", 2026-02-20 | five root commits (below), earliest 2026-07-04 |
| Ends | `717a1a7`, 2026-10-08 | today |
| Commits | 651 | 245 |
| Kept by | branch `ccr-7ab77dc4-6rensf`, the release tags, and GitHub's PR refs (`refs/pull/*/head`) | `main` |

`git merge-base main ccr-7ab77dc4-6rensf` finds nothing: the lines are
unrelated. `main` has five commits with no parent:

| Root on `main` | Date | Identical commit on the original line |
|---|---|---|
| `ceef10b` Merge pull request #56 | 2026-07-04 | `7ec571f` (whose parents `5e520ce`, `69f1602` are not on `main`) |
| `caa0693` chore: wire real Render URL | 2026-07-04 | `302dac4` |
| `b64ff05` test+docs: address AI review | 2026-07-04 | `6018261` |
| `deba171` fix(ai): fail closed when the model returns unparseable output | 2026-07-27 | `ded73dd` |
| `10b9f70` A model's confidence in itself is labelled as its own guess | 2026-10-14 | none (after the original line ends) |

**What the rewrite changed: ancestry, not content.** 184 of `main`'s 245
commits have a twin on the original line with the same author date, the same
subject and an identical tree, the four roots above among them. So no file
was removed from any of those snapshots: `main` lost its link to everything
before 2026-07-04, and copies of later commits were re-created under new
hashes. **The repository does not record why** — no commit, issue or
document mentions the rewrite.

This is why each change after July appears twice in `git log --all`, and why
no release tag is an ancestor of `main`.

## Releases

| Version | Tag | Commit (original line) | Date | Same tree on `main` |
|---|---|---|---|---|
| 2.1 | `v2.1` | `65fbb58` | 2026-03-05 | — (before `main` begins) |
| 3.0.2 | `v3.0.2` and `V3.0.2` | `1e7f8b3` | 2026-03-16 | — |
| 4.2.0 | `v4.2.0` | `dcf2c32` | 2026-06-08 | — |
| 5.0.0 | `v5.0.0` † | `b9a003f` (PR #49 merge) | 2026-07-01 | — |
| 6.0.0 | `v6.0.0` | `d14bbac` | 2026-07-04 | `142d5bb` |
| 6.1.0 | `v6.1.0` | `632129c` | 2026-07-05 | `e310a81` |
| 6.1.1 | `v6.1.1` | `8cac65c` | 2026-07-10 | `2c2547d` |
| 6.2.0 | `v6.2.0` | `eeaac98` | 2026-07-11 | `9f6a833` |
| 6.3.0 | `v6.3.0` | `1dd431f` | 2026-07-16 | `48c7ea8` |
| 7.0.0 | `v7.0.0` | `1408bdb` | 2026-08-03 | `476e2d7` |
| 7.1.0 | `v7.1.0` | `a07d7e2` | 2026-08-03 | `5c11937` |
| 7.1.1 | `v7.1.1` | `a22a613` | 2026-08-07 | `5f48c34` |
| 7.2.0 | `v7.2.0` † | `0b9fbfd` (PR #84 merge) | 2026-08-22 | `53eb6d9` |

† Had a CHANGELOG entry and a version number in the code, but no tag. The
release point is the merge of the PR that set the version (`pyproject.toml`
5.0.0 at `b9a003f`; 7.2.0 in `pyproject.toml` and `app/__init__.py` at
`0b9fbfd`). The tags are created by `scripts/publish-history-tags.sh`.

Everything on `main` after `53eb6d9` is **7.3.0**: the CHANGELOG lists it
under *V7.3.0*, and the version is set in every manifest by the commit
`chore(release): v7.3.0`. Once that commit is on `main`, tag the merge commit:

```
git tag -a v7.3.0 -m "v7.3.0" <merge commit> && git push origin v7.3.0
```

**3.0.2 has two tags and two GitHub Releases.** `V3.0.2` carries the original
release (2026-03-16, hand-written notes). `v3.0.2` points at the same commit
and its Release was created on 2026-11-23 by the CI release job, with
generated notes. Case-only twins break `git fetch` on case-insensitive file
systems (macOS, Windows): both refs map to one file. The fix — move the
original Release onto `v3.0.2`, delete the generated duplicate, then delete
`V3.0.2` — deletes a Release, so it is left for the maintainer;
`scripts/publish-history-tags.sh --fix-3.0.2` does it, after printing what
it will change.

## Paper versions

The replication package (`research/`) has lived on the `research` branch
since `a94ddfa` ("move research/ to the research branch").

| Tag | Commit | What it is |
|---|---|---|
| `paper/emse-2026-09-01` † | `7c5fdd1` (PR #101 merge) | EMSE manuscript as prepared for submission: three scanners, ten shared credential types |
| `paper/emse-774-and-tse-draft-2026-10-22` † | `3f56d6b` (`research` tip) | 774-type EMSE revision, and the six-scanner IEEE TSE draft |
| `paper/subject-38b2013` † | `38b2013` | The subject commit the replication package pins and `reproduce.sh` verifies |

`38b2013` is on the original line only. Its twin on `main`, `05d817f`, has
an identical tree, but the package verifies the hash, so the tag is what
keeps it resolvable by name. **Do not delete `ccr-7ab77dc4-6rensf` until
`paper/subject-38b2013` is published** — until then that branch and the PR
refs are what keep the commit alive.

† Created by `scripts/publish-history-tags.sh`.

## Branches

| Branch | Holds |
|---|---|
| `main` | the application |
| `research` | the replication package and manuscripts |
| `badges` | CI-generated badge data |
| `ccr-7ab77dc4-6rensf` | the original line (tip `717a1a7`); also PR #109's head |

## So it does not happen again

- **Commit messages** are checked on every pull request (CI job *Commit
  messages*, `scripts/check_commit_messages.py`) with the same definition the
  push handler uses. The push handler can only report a bad message once it is
  on `main` — issue #118 listed 73 — where rewording it means rewriting history.
- **`main` is never rewritten.** A force-push re-hashes every later commit,
  detaches every tag from `main`, and breaks any hash quoted elsewhere —
  this repository's paper pins one.
- **A release** is: the version in `pyproject.toml` and `app/__init__.py`,
  the CHANGELOG heading, and an annotated tag `vX.Y.Z` on the merge commit on
  `main`. Pushing the tag runs CI, whose release job publishes the GitHub
  Release when every gate passes.

## Reconnecting `main` to its first four months (not done)

Because the roots are content-identical, `main` could regain the
2026-02-20 → 2026-07-04 history without rewriting anything: a merge commit
whose second parent is `7ec571f` (the original PR #56 merge), made with
`git merge -s ours --allow-unrelated-histories`, adds that history to `main`'s
ancestry and changes no file. `v2.1`, `v3.0.2`, `v4.2.0` and `v5.0.0` would
then be ancestors of `main`; the later tags would still sit on their twins.
It is a structural decision about the project's history, so it is the
maintainer's to make.

## Reproducing these numbers

```bash
git fetch origin '+refs/heads/*:refs/remotes/origin/*' --tags
OLD=origin/ccr-7ab77dc4-6rensf
git merge-base origin/main $OLD || echo "no common ancestor"
git rev-list --count $OLD; git rev-list --count origin/main
git rev-list --max-parents=0 origin/main            # the roots
git branch -r --contains "$(git rev-list -n1 v7.1.1)"  # where a tag lives
# twins: same author date and subject on both lines, then compare %T (tree)
git log --format='%T %ad %s' --date=iso-strict origin/main | sort > /tmp/main
git log --format='%T %ad %s' --date=iso-strict $OLD | sort > /tmp/old
comm -12 /tmp/main /tmp/old | wc -l                # identical-tree twins
```
