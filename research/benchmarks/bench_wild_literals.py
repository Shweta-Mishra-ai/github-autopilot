"""
bench_wild_literals.py — the boundary defects on real credential values, in
the contexts real code puts them.

WHY THIS EXPERIMENT
  Every boundary result in the paper is measured on generated values, and the
  real-code part (bench_realworld_multilang.py, Part B) found 80 provider-
  prefixed literals in 9.87 million lines, 3 of them in a context Gitleaks
  rejects. That cannot say whether the defects matter for credentials that
  actually occur. This harness asks it directly, at scale.

DESIGN: A METAMORPHIC TEST ON REAL VALUES
  For each occurrence of a provider-format literal in a public file, one-line
  files are scanned under five conditions:
    control  the battery's canonical line, cfg_value = "<value>", as s<n>.txt
    line     the real line, byte for byte, as s<n>.txt
    file     the real line, byte for byte, under the file's real name
    follow   the real line with ONE change: the character right after the
             value replaced by a space (no file when the value ends the line)
    lead     the real line with ONE change: everything before the value
             replaced by the canonical line's text before it, cfg_value = "
  `line` and `control` differ only in the text around the value: same value,
  same file name pattern, same tools. A miss on `line` with a detection on
  `control` is therefore caused by the context -- the metamorphic relation
  of the paper, on a value someone wrote rather than one we generated.
  `follow` and `lead` are interventions that locate the cause inside the
  context: a miss on `line` that `follow` restores was caused by the one
  character after the value, which is what a terminator defect predicts; one
  that only `lead` restores was caused by the text before it.
  `file` against `line` isolates effects of the file's name (path allowlists,
  file-type handling), which are not boundary effects and are reported apart.

ORACLE
  A detection is a rule that names the value's provider (label matching,
  bench_multitool.label_matches over the types the value matches). Generic
  rules (Gitleaks generic-api-key, Nosey Parker np.generic.*) name no provider
  and never count, exactly as in the battery.

CORPUS (purposive, stated)
  GitHub code search for the distinctive literal prefixes of the battery's
  prefix types (bench_realworld_multilang.literal_prefixes over the 1,238
  battery types), at most PAGES_PER_PREFIX pages of 100 files each. Every hit
  is pinned by the commit in its URL, downloaded from that commit, and checked
  against its git blob hash. Files are selected BECAUSE they hold such a
  literal: this measures how scanners treat literals that occur, not how often
  code holds one.
  Excluded: private-key types and prefixes (we do not fetch private keys for a
  boundary study), lines over MAX_LINE characters (minified or data), files
  over 1 MiB, non-UTF-8 files, and lines holding two literals of one provider
  (a per-file oracle cannot tell which one was found; counted).

ETHICS
  Values are never written to results, logged, verified against a provider or
  used. The downloaded files and the trees built from them live outside the
  repository (WILD_ROOT) and are deleted with `clean`. Results hold, per
  occurrence: provider, types, context class and outcomes -- no value and no
  hash of one.

Stages (each reads the previous one's output):
  search  -> manifest.jsonl       code search, pinned hits
  fetch   -> files/<blob>          downloads, blob-hash verified
  extract -> occurrences.jsonl     (+ values.jsonl, scratch only)
  build   -> trees/{control,line,file,follow,lead}
  scan    -> scans/<tool>.json     one entry per configured tool/version
  analyse -> stdout (JSON)         the numbers the paper reports
  export  -> per-occurrence records, publishable (no value, no location)
  clean   -> deletes files/, trees/ and values.jsonl
Run: python bench_wild_literals.py <stage>
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import time
import tomllib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_gitleaks_fulltable as gl  # noqa: E402
import bench_multitool as bm  # noqa: E402
import bench_realworld_multilang as rw  # noqa: E402
import bench_threetool_expanded as tt  # noqa: E402

logging.disable(logging.CRITICAL)

WILD = os.environ.get("WILD_ROOT", os.path.join(gl._ROOT, "wild"))
MULTITOOL = os.environ.get(
    "MULTITOOL_RESULTS", os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "results", "multitool_bench.json"))
PAGES_PER_PREFIX = int(os.environ.get("PAGES_PER_PREFIX", "2"))
SEARCH_INTERVAL_S = 6.5  # code search allows 10 requests a minute
MAX_LINE = 2000
MAX_BYTES = 1 << 20
SEED = 20261202

# Prefixes too generic to search for: they occur in almost every file.
NOT_SEARCHED = {"https://", "http", "ftp", "ldap", "amqp", "mongodb", "jdbc:",
                "sk-", "xox", "eyJ", "EAA", "API-", "api-", "BSA", "cio", "dt0",
                "fm1", "fc-", "ext_", "sc_", "sl.", "v1.0-", "pat.", "sat.",
                "A3T", "https://hooks"}
PRIVATE_KEY_PREFIXES = ("LS0tLS1CRUdJTi", "AGE-SECRET-KEY")


def _p(*parts):
    return os.path.join(WILD, *parts)


# ── the types ───────────────────────────────────────────────────────────────
def all_types():
    # keyword_heads() decides whether a rule has a keyword by drawing samples
    # from the global generator, so the battery seeds it before building types;
    # seeding the same way here, with the same call order, gives the battery's
    # exact type set (checked against its recorded strata in the tests).
    random.seed(bm.SEED)
    cfg = tomllib.loads(open(gl.GITLEAKS_TOML, "rb").read().decode())
    th, _ = tt.types_trufflehog(tt.TRUFFLEHOG_SRC)
    glt = [t for t in tt.types_gitleaks(cfg) if t["id"] != f"GL:{gl.GENERIC}"]
    npt, _ = bm.types_from_rust_rules(
        "NP", bm.load_noseyparker_rules(bm.NOSEYPARKER_RULES), bm._skip_np)
    kft, _ = bm.types_from_rust_rules(
        "KF", bm.load_kingfisher_rules(bm.KINGFISHER_RULES), bm._skip_kf)
    return glt + th + tt.types_autopilot() + npt + kft


def anchor_types():
    """The battery's prefix types (not keyword-anchored, not private keys)
    that start with a literal of at least three characters."""
    per_type = json.load(open(MULTITOOL))["per_type"]
    out = []
    for t in all_types():
        if t["kw_pattern"] or t["id"] not in per_type:
            continue
        if re.search(r"(?i)private[ -]?key", t["id"]):
            continue
        # A type that names no provider (KF:betterleaks.generic-credential-uri)
        # can never be label-matched, so no outcome on it could be judged.
        if per_type[t["id"]]["provider"] == "generic":
            continue
        pres = [p for p in rw.literal_prefixes(t["secret"])
                if not p.startswith(PRIVATE_KEY_PREFIXES)]
        if not pres:
            continue
        out.append({"id": t["id"], "prefixes": pres,
                    "provider": per_type[t["id"]]["provider"],
                    "search": re.compile(r"(?<![A-Za-z0-9_])(" + t["secret"] + r")", re.ASCII)})
    return out


def search_prefixes(anchors):
    pres = sorted({p for a in anchors for p in a["prefixes"]})
    pres = [p for p in pres if p not in NOT_SEARCHED
            and (len(p) >= 4 or p in ("hf_", "r8_", "SG."))]
    only = os.environ.get("ONLY_PREFIXES")  # a pilot run: comma-separated
    return [p for p in pres if p in only.split(",")] if only else pres


# ── search ──────────────────────────────────────────────────────────────────
def _gh_search(prefix, page):
    for attempt in range(6):
        p = subprocess.run(
            ["gh", "api", "-X", "GET", "search/code", "-f", f'q="{prefix}"',
             "-f", "per_page=100", "-f", f"page={page}"],
            capture_output=True, text=True, timeout=120)
        if p.returncode == 0:
            return json.loads(p.stdout)
        err = (p.stderr + p.stdout).lower()
        if "rate limit" in err or "abuse" in err or "403" in err or "secondary" in err:
            time.sleep(60 * (attempt + 1))
            continue
        if "422" in err or "cannot be searched" in err:
            return {"items": [], "total_count": 0, "error": "422"}
        time.sleep(10)
    return {"items": [], "total_count": 0, "error": "gave up after retries"}


_BLOB_URL = re.compile(r"https://github\.com/([^/]+/[^/]+)/blob/([0-9a-f]{40})/(.+)")


def stage_search():
    os.makedirs(WILD, exist_ok=True)
    out = _p("manifest.jsonl")
    done = set()
    if os.path.exists(out):
        done = {json.loads(line)["query"] for line in open(out)}
    seen = set()
    if os.path.exists(out):
        seen = {json.loads(line)["blob"] for line in open(out)}
    # A page that returned only already-seen files leaves no manifest line;
    # the search log records it, so a resumed run does not query it again.
    if os.path.exists(_p("search_log.jsonl")):
        for line in open(_p("search_log.jsonl")):
            r = json.loads(line)
            if not r.get("error"):
                done.add(f"{r['prefix']}#{r['page']}")
    log = open(_p("search_log.jsonl"), "a")
    prefixes = search_prefixes(anchor_types())
    print(f"{len(prefixes)} prefixes to search", file=sys.stderr)
    # A second round can fetch later pages for the prefixes the first one
    # found productive (PAGE_START=2 ONLY_PREFIXES=...).
    page_start = int(os.environ.get("PAGE_START", "1"))
    with open(out, "a") as fh:
        for prefix in prefixes:
            for page in range(page_start, PAGES_PER_PREFIX + 1):
                q = f"{prefix}#{page}"
                if q in done:
                    continue
                res = _gh_search(prefix, page)
                time.sleep(SEARCH_INTERVAL_S)
                items = res.get("items", [])
                log.write(json.dumps({"prefix": prefix, "page": page,
                                      "total_count": res.get("total_count"),
                                      "returned": len(items),
                                      "error": res.get("error")}) + "\n")
                log.flush()
                new = 0
                for it in items:
                    m = _BLOB_URL.match(it.get("html_url", ""))
                    if not m or it["sha"] in seen:
                        continue
                    seen.add(it["sha"])
                    new += 1
                    fh.write(json.dumps({"query": q, "prefix": prefix,
                                         "repo": m.group(1), "commit": m.group(2),
                                         "path": m.group(3), "blob": it["sha"]}) + "\n")
                fh.flush()
                print(f"{prefix} p{page}: {len(items)} returned, {new} new "
                      f"(total_count {res.get('total_count')})", file=sys.stderr)
                if len(items) < 100:
                    break


# ── fetch ───────────────────────────────────────────────────────────────────
def _git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _fetch_one(rec):
    import requests

    path = _p("files", rec["blob"])
    if os.path.exists(path):
        return "cached"
    url = (f"https://raw.githubusercontent.com/{rec['repo']}/{rec['commit']}/"
           f"{quote(rec['path'], safe='/')}")
    for attempt in range(4):
        try:
            r = requests.get(url, timeout=60)
        except requests.RequestException:
            time.sleep(2 ** attempt)
            continue
        if r.status_code == 200:
            data = r.content
            if len(data) > MAX_BYTES:
                return "too_large"
            if _git_blob_sha(data) != rec["blob"]:
                return "hash_mismatch"
            with open(path + ".part", "wb") as fh:
                fh.write(data)
            os.replace(path + ".part", path)
            return "ok"
        if r.status_code in (404, 451):
            return f"http_{r.status_code}"
        time.sleep(2 ** attempt)
    return "failed"


def stage_fetch():
    os.makedirs(_p("files"), exist_ok=True)
    recs = [json.loads(line) for line in open(_p("manifest.jsonl"))]
    with ThreadPoolExecutor(max_workers=8) as ex:
        outcomes = list(ex.map(_fetch_one, recs))
    status = Counter(outcomes)
    with open(_p("fetch_status.json"), "w") as fh:
        json.dump({"n_manifest": len(recs), "status": dict(status),
                   "per_blob": {r["blob"]: o for r, o in zip(recs, outcomes, strict=True)}},
                  fh)
    print(json.dumps(dict(status)), file=sys.stderr)


# ── extract ─────────────────────────────────────────────────────────────────
def follow_class(ch):
    return rw.follow_class(ch)


_TEST_PATH = re.compile(r"(?i)(^|/)(tests?|spec|specs|__tests__|fixtures?|testdata|"
                        r"examples?|samples?|docs?|demo)(/|$)|(^|/)test_|_test\.|\.md$|"
                        r"README|\.example|\.sample|\.template")


# A line that tells a scanner to skip it. Such a line is no test of where a
# credential ends: Gitleaks reported values in their control line and not on
# lines ending "// gitleaks:allow". Each tool's own spelling, from its source
# or binary: Gitleaks and Betterleaks gitleaks:allow, Betterleaks also
# betterleaks:allow, Kingfisher kingfisher:ignore, TruffleHog
# trufflehog:ignore, detect-secrets "pragma: allowlist secret". (detect-secrets'
# "nextline" form acts on the following line, which a one-line file lacks.)
_DIRECTIVE = re.compile(
    r"(?i)gitleaks:allow|betterleaks:allow|kingfisher:ignore|trufflehog:ignore|"
    r"pragma:\s*allowlist\s+secret")


def line_occurrences(line, by_prefix, prefix_re, provider_of):
    """The literals on one line, as [(start, value, type ids, providers)], and
    a Counter of the reasons a match on it was not kept. At each start the
    longest match is the value; every type matching there is listed."""
    skipped = Counter()
    found = defaultdict(lambda: ["", []])  # start -> [longest value, types]
    for p in {m.group(0) for m in prefix_re.finditer(line)}:
        for a in by_prefix[p]:
            for m in a["search"].finditer(line):
                s, v = m.start(1), m.group(1)
                cur = found[s]
                if len(v) > len(cur[0]):
                    cur[0] = v
                if a["id"] not in cur[1]:
                    cur[1].append(a["id"])
    provs = Counter()
    per_start = []
    for s, (v, tids) in sorted(found.items()):
        e = s + len(v)
        # Followed by a letter or digit, the match is the start of a
        # longer token (AKIA + 16 inside a base64 blob), not a
        # credential written as one.
        if e < len(line) and line[e].isascii() and line[e].isalnum():
            skipped["followed_by_alnum"] += 1
            continue
        prov = sorted({provider_of[t] for t in tids})
        per_start.append((s, v, sorted(tids), prov))
        # Counted only over credentials written as one: a junk substring of a
        # provider's shape used to make a real literal on the same line
        # "one of two" and drop it.
        for pv in prov:
            provs[pv] += 1
    kept = []
    for s, v, tids, prov in per_start:
        if any(provs[pv] > 1 for pv in prov):
            skipped["two_literals_one_provider"] += 1
            continue
        kept.append((s, v, tids, prov))
    return kept, skipped


_LANG = {"py": "Python", "ipynb": "Python", "js": "JavaScript", "mjs": "JavaScript", "cjs": "JavaScript",
         "jsx": "JavaScript", "ts": "TypeScript", "tsx": "TypeScript", "go": "Go", "java": "Java",
         "kt": "Kotlin", "rb": "Ruby", "php": "PHP", "cs": "C#", "rs": "Rust", "swift": "Swift",
         "sh": "Shell", "bash": "Shell", "zsh": "Shell", "ps1": "PowerShell",
         "yml": "YAML", "yaml": "YAML", "json": "JSON", "toml": "TOML", "ini": "INI/conf",
         "cfg": "INI/conf", "conf": "INI/conf", "properties": "INI/conf", "env": ".env",
         "md": "Markdown", "rst": "Docs", "txt": "Text", "html": "HTML", "htm": "HTML",
         "vue": "JavaScript", "xml": "XML", "tf": "Terraform", "dart": "Dart", "c": "C/C++",
         "cpp": "C/C++", "h": "C/C++", "sql": "SQL", "log": "Log"}


def file_language(path):
    """A coarse language for a file, from its name. .env files (and
    .env.local etc.) are named, not suffixed."""
    name = os.path.basename(path).lower()
    if name == ".env" or name.startswith(".env."):
        return ".env"
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    return _LANG.get(ext, "other")


def keyword_anchor_types():
    """The battery's keyword types: a provider keyword (the rule's own keyword
    pattern) and the secret's pattern. Generic providers cannot be
    label-matched and are left out, as for prefix types."""
    per_type = json.load(open(MULTITOOL))["per_type"]
    out = []
    for t in all_types():
        if not t["kw_pattern"] or t["id"] not in per_type:
            continue
        if per_type[t["id"]]["provider"] == "generic":
            continue
        try:
            kw = re.compile(t["kw_pattern"], re.I | re.ASCII)
            sec = re.compile(t["secret"], re.ASCII)
        except re.error:
            continue
        out.append({"id": t["id"], "provider": per_type[t["id"]]["provider"],
                    "kw": kw, "kw_src": t["kw_pattern"], "secret": sec,
                    "kw_needs": required_literals(t["kw_pattern"])})
    return out


def required_literals(pattern, min_len=3):
    """Lower-case strings at least one of which occurs in every match of
    `pattern` (lower-cased), or None when that cannot be shown. A line holding
    none of them cannot match, so the keyword pattern need not run on it: a
    prefilter that only skips work, never a match (checked in the tests and
    against the corpus). Conservative: anything not understood gives None."""
    try:
        import re._parser as sre
        from re._constants import (LITERAL, IN, SUBPATTERN, BRANCH, MAX_REPEAT,
                                   MIN_REPEAT, POSSESSIVE_REPEAT, ATOMIC_GROUP)
        tree = sre.parse(pattern)
    except Exception:  # noqa: BLE001 - unknown syntax: no prefilter
        return None

    def one_char(op, av):
        if op == LITERAL:
            return chr(av).lower()
        if op == IN:  # a class of one letter in either case, e.g. [Ee]
            chars = {chr(v).lower() for o, v in av if o == LITERAL}
            if len(chars) == 1 and all(o == LITERAL for o, _ in av):
                return chars.pop()
        return None

    def best(cands):
        cands = [c for c in cands if c and min(map(len, c)) >= min_len]
        return max(cands, key=lambda c: min(map(len, c))) if cands else None

    def seq(items):
        cands, run = [], ""
        for op, av in items:
            ch = one_char(op, av)
            if ch is not None:
                run += ch
                continue
            if run:
                cands.append({run})
                run = ""
            if op == SUBPATTERN:
                cands.append(seq(av[-1]))
            elif op == ATOMIC_GROUP:
                cands.append(seq(av))
            elif op == BRANCH:
                alts = [seq(b) for b in av[1]]
                if all(alts):
                    cands.append(set().union(*alts))
            elif op in (MAX_REPEAT, MIN_REPEAT, POSSESSIVE_REPEAT) and av[0] >= 1:
                cands.append(seq(av[2]))
        if run:
            cands.append({run})
        return best(cands)

    return seq(tree)


# Between a keyword and its value: the rest of the identifier, an optional
# closing quote, an assignment operator, an optional opening quote
# (HEROKU_API_KEY = "<v>", "heroku_key": "<v>", heroku_token: <v>).
_KW_GAP = re.compile(r"[\w.\-]*['\"]?\s*(?:=>|:=|=|:)\s*['\"]?")
KW_WINDOW = 80

# Words that name no provider. Some rules' keywords are only these (Nosey
# Parker's Facebook rule fires after `key` or `secret`), and some providers'
# keywords are substrings of ordinary words (`box` in `sandbox`, `line` in
# `pipeline`), so a keyword match alone does not say whose credential it is.
_GENERIC_WORDS = frozenset(
    "key keys token tokens secret secrets api app application client consumer "
    "customer session access auth password pass user id private public bearer "
    "bootstrap value config".split())
_IDENT_CHARS = re.compile(r"[A-Za-z0-9_.\-]")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _identifier_at(line, start, end=None):
    """The identifier at the first identifier character of line[start:end]."""
    end = len(line) if end is None else end
    while start < end and not _IDENT_CHARS.match(line[start]):
        start += 1
    i = start
    while i > 0 and _IDENT_CHARS.match(line[i - 1]):
        i -= 1
    j = start
    while j < len(line) and _IDENT_CHARS.match(line[j]):
        j += 1
    return line[i:j]


def names_provider(identifier, provider, needs):
    """Whether the identifier holding a keyword names the provider: some run
    of its word components (split at _ . - and camelCase), joined, is the
    provider label, starts with it, or is a prefix of it of three or more
    letters (SUMO_ for sumologic), or equals one of the rule's own
    non-generic keywords (JIRA_ for atlassian). Components, not substrings,
    so SANDBOX_TOKEN does not name box and PIPELINE_ does not name line."""
    if provider.lower() in _GENERIC_WORDS:
        return False
    parts = [c.lower() for c in re.split(r"[_.\-]+", _CAMEL.sub("_", identifier)) if c]
    prov = re.sub(r"[^a-z0-9]", "", provider.lower())
    own = {n.strip("_-. ") for n in (needs or ())}
    own = {n for n in own if len(n) >= 4 and n not in _GENERIC_WORDS}
    for i in range(len(parts)):
        run = ""
        for j in range(i, len(parts)):
            run += parts[j]
            if (run == prov or run.startswith(prov) and len(prov) >= 3
                    or prov.startswith(run) and len(run) >= 3 and run not in _GENERIC_WORDS
                    or run in own):
                return True
    return False


def trie_regex(words):
    """A regular expression matching exactly the given literals, written as a
    trie (shared prefixes factored out), which Python's engine searches far
    faster than a flat alternation of hundreds of literals."""
    trie = {}
    for w in words:
        node = trie
        for ch in w:
            node = node.setdefault(ch, {})
        node[""] = {}

    def emit(node):
        end = "" in node
        alts = [re.escape(ch) + emit(sub) for ch, sub in sorted(node.items()) if ch]
        if not alts:
            return ""
        body = alts[0] if len(alts) == 1 else "(?:" + "|".join(alts) + ")"
        return f"(?:{body})?" if end else body

    return emit(trie)


class KeywordIndex:
    """Which keyword anchors could match a line, from one scan of it for all
    their required literals (required_literals). A lookahead finds a literal
    at every position; where two start at one position the alternation
    reports the longer, so every literal that is a prefix of a found one is
    added. Anchors without required literals are always candidates. The
    result is the anchors, in their original order, whose literal test
    passes: the same set the per-anchor test gives, found once per line."""

    def __init__(self, anchors):
        self.anchors = anchors
        self.always = [i for i, a in enumerate(anchors) if not a.get("kw_needs")]
        self.by_lit = defaultdict(list)
        for i, a in enumerate(anchors):
            for n in a.get("kw_needs") or ():
                self.by_lit[n].append(i)
        lits = sorted(self.by_lit, key=len, reverse=True)
        self.prefixes = {n: [m for m in lits if m != n and n.startswith(m)] for n in lits}
        self.rx = re.compile("(?=(" + "|".join(map(re.escape, lits)) + "))") if lits else None
        self.always_rx = [anchors[i]["kw"] for i in self.always]
        self.gate = re.compile(trie_regex(lits)) if lits else None

    def candidates(self, line):
        low = line.lower()
        present = set()
        if self.rx is not None:
            for m in self.rx.finditer(low):
                lit = m.group(1)
                if lit not in present:
                    present.add(lit)
                    present.update(self.prefixes[lit])
        idx = set(self.always)
        for lit in present:
            idx.update(self.by_lit[lit])
        return [self.anchors[i] for i in sorted(idx)]

    def may_match(self, line):
        """Whether any anchor's keyword pattern matches the line: the
        alternation of all of them matches exactly where one does, and one
        with required literals can match only on a line holding one of them,
        so only the candidates' own patterns are run."""
        if self.gate is not None and self.gate.search(line.lower()):
            return any(a["kw"].search(line) for a in self.candidates(line))
        return any(rx.search(line) for rx in self.always_rx)


def keyword_occurrences(line, anchors, taken=(), index=None):
    """Values that follow a provider keyword on the line, as
    [(start, value, type ids, providers, identifier)], and a Counter of the
    reasons a candidate was not kept. A candidate is the first match of the
    type's secret pattern after the keyword, and it counts only if the gap
    between them is an identifier tail and an assignment (_KW_GAP), so a hash
    elsewhere on the line is never taken for the credential. Starts already
    taken by a prefix occurrence are skipped."""
    skipped = Counter()
    found = {}
    if index is not None:
        anchors = index.candidates(line)
    else:
        low = line.lower()
        anchors = [a for a in anchors
                   if not a.get("kw_needs") or any(n in low for n in a["kw_needs"])]
    for a in anchors:
        for km in a["kw"].finditer(line):
            if not km.group(0):
                continue
            window = line[km.end():km.end() + KW_WINDOW]
            vm = a["secret"].search(window)
            if not vm or not vm.group(0):
                continue
            s = km.end() + vm.start()
            v = vm.group(0)
            e = s + len(v)
            if not _KW_GAP.fullmatch(line[km.end():s]):
                skipped["keyword_gap_not_an_assignment"] += 1
                continue
            if s in taken:
                continue
            if not names_provider(_identifier_at(line, km.start(), km.end()), a["provider"],
                                  a.get("kw_needs")):
                skipped["identifier_does_not_name_provider"] += 1
                continue
            if e < len(line) and line[e].isascii() and line[e].isalnum():
                skipped["followed_by_alnum"] += 1
                continue
            ident = re.sub(r"[^A-Za-z0-9_]", "_", km.group(0))
            cur = found.setdefault(s, [v, [], set(), ident])
            if len(v) > len(cur[0]):
                cur[0] = v
            if a["id"] not in cur[1]:
                cur[1].append(a["id"])
            cur[2].add(a["provider"])
    provs = Counter(p for v, t, ps, _k in found.values() for p in ps)
    kept = []
    for s, (v, tids, ps, ident) in sorted(found.items()):
        if any(provs[p] > 1 for p in ps):
            skipped["two_literals_one_provider"] += 1
            continue
        kept.append((s, v, sorted(tids), sorted(ps), ident))
    return kept, skipped


def stage_extract():
    anchors = anchor_types()
    by_prefix = defaultdict(list)
    for a in anchors:
        for p in a["prefixes"]:
            by_prefix[p].append(a)
    prefix_re = re.compile("|".join(re.escape(p) for p in sorted(by_prefix, key=len, reverse=True)))
    provider_of = {a["id"]: a["provider"] for a in anchors}
    kw_anchors = keyword_anchor_types()
    kw_index = KeywordIndex(kw_anchors)
    status = json.load(open(_p("fetch_status.json")))["per_blob"]
    recs = [json.loads(line) for line in open(_p("manifest.jsonl"))]
    occ, values = [], {}
    seen_key = {}
    # Occurrences of one value share an arbitrary group number (order of first
    # appearance): a documentation example copied into a hundred repositories
    # is one value, and results can say so without holding the value or a
    # hash of it.
    group_of = {}
    skipped = Counter()
    for rec in recs:
        if status.get(rec["blob"]) not in ("ok", "cached"):
            skipped["not_fetched"] += 1
            continue
        raw = open(_p("files", rec["blob"]), "rb").read()
        if b"\0" in raw[:8192]:
            skipped["binary"] += 1
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            skipped["not_utf8"] += 1
            continue
        for ln, line in enumerate(text.split("\n"), 1):
            line = line[:-1] if line.endswith("\r") else line
            has_prefix = prefix_re.search(line)
            has_kw = kw_index.may_match(line)
            if not (has_prefix or has_kw):
                continue
            if len(line) > MAX_LINE:
                skipped["long_line"] += 1
                continue
            kept = []
            if has_prefix:
                kp, why = line_occurrences(line, by_prefix, prefix_re, provider_of)
                skipped.update(why)
                kept += [(s_, v_, t_, p_, None) for s_, v_, t_, p_ in kp]
            if has_kw:
                kk, why = keyword_occurrences(line, kw_anchors, taken={k[0] for k in kept},
                                              index=kw_index)
                skipped.update({f"keyword:{k}": n for k, n in why.items()})
                kept += kk
            for s, v, tids, prov, kw_ident in kept:
                key = (v, line)
                if key in seen_key:
                    o = occ[seen_key[key]]
                    o["n_copies"] += 1
                    o["_repos"].add(rec["repo"])
                    continue
                e = s + len(v)
                oid = f"o{len(occ):06d}"
                seen_key[key] = len(occ)
                values[oid] = {"value": v, "line": line, "start": s,
                               # keyword types keep their keyword in the control line
                               "key": f"{kw_ident}_value" if kw_ident else "cfg_value"}
                occ.append({
                    "id": oid, "repo": rec["repo"], "commit": rec["commit"],
                    "path": rec["path"], "blob": rec["blob"], "line_no": ln,
                    "query_prefix": rec["prefix"], "types": tids, "providers": prov,
                    "anchor": "keyword" if kw_ident else "prefix",
                    "language": file_language(rec["path"]),
                    "follow": follow_class(line[e] if e < len(line) else ""),
                    "precede": follow_class(line[s - 1] if s > 0 else ""),
                    "last_char": v[-1], "length": len(v),
                    "test_or_doc_path": bool(_TEST_PATH.search(rec["path"])),
                    "value_group": group_of.setdefault(v, len(group_of)),
                    "suppression_directive": bool(_DIRECTIVE.search(line)),
                    "n_copies": 1, "_repos": {rec["repo"]},
                })
    for o in occ:
        o["n_repos"] = len(o.pop("_repos"))
    with open(_p("occurrences.jsonl"), "w") as fh:
        for o in occ:
            fh.write(json.dumps(o) + "\n")
    with open(_p("values.jsonl"), "w") as fh:  # scratch only: never published
        for oid, rec in values.items():
            fh.write(json.dumps({"id": oid, **rec}) + "\n")
    with open(_p("extract_status.json"), "w") as fh:
        json.dump({"n_occurrences": len(occ), "skipped": dict(skipped),
                   "n_files_with_occurrence": len({o["blob"] for o in occ})}, fh)
    print(json.dumps({"occurrences": len(occ), "skipped": dict(skipped)}), file=sys.stderr)


# ── build ───────────────────────────────────────────────────────────────────
CONDITIONS = ("control", "line", "file", "follow", "lead")


def _safe_name(path):
    name = os.path.basename(path) or "file"
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[:120]


def interventions(real, start, value, canonical):
    """The two one-change variants of a real line: (follow, lead).

    follow: the character right after the value replaced by a space, which
    every terminator in the study accepts; None when the value ends the line,
    where there is no character to change. lead: the text before the value
    replaced by the canonical line's text before it, the rest kept byte for
    byte. Each keeps the value and changes one side of it, so a detection a
    variant restores locates the cause of a miss on that side."""
    end = start + len(value)
    if real[start:end] != value:  # not an assert: it must hold under python -O too
        raise ValueError("the value is not at its recorded offset")
    follow = real[:end] + " " + real[end + 1:] if end < len(real) else None
    lead = canonical[:canonical.index(value)] + real[start:]
    return follow, lead


def stage_build():
    for c in CONDITIONS:
        shutil.rmtree(_p("trees", c), ignore_errors=True)
        os.makedirs(_p("trees", c))
    occ = {json.loads(line)["id"]: json.loads(line) for line in open(_p("occurrences.jsonl"))}
    n_follow = 0
    for line in open(_p("values.jsonl")):
        rec = json.loads(line)
        oid, v, real = rec["id"], rec["value"], rec["line"]
        n = int(oid[1:])
        sid = f"s{n:07d}"
        canonical = gl.PREFIX_CONTEXTS["canonical"](rec.get("key", "cfg_value"), v)
        follow, lead = interventions(real, rec["start"], v, canonical)
        texts = {"control": canonical, "line": real, "follow": follow, "lead": lead}
        for c, text in texts.items():
            if text is None:
                continue
            with open(_p("trees", c, f"{sid}.txt"), "w", newline="") as fh:
                fh.write(text + "\n")
        n_follow += follow is not None
        d = _p("trees", "file", sid)
        os.makedirs(d)
        with open(os.path.join(d, _safe_name(occ[oid]["path"])), "w", newline="") as fh:
            fh.write(real + "\n")
    print(f"built {len(occ)} occurrences x {len(CONDITIONS)} conditions "
          f"({n_follow} with a character after the value)", file=sys.stderr)


# ── scan ────────────────────────────────────────────────────────────────────
_SID_ANY = re.compile(r"(?:^|/)(s\d{7})(?:\.txt$|/)")


def _sid_of(path):
    m = _SID_ANY.search(path or "")
    return m.group(1) if m else None


def _scratch():
    """A private temporary directory for one scanner run's report or datastore.
    Runs used to write under WILD_ROOT/scans, which does not exist when another
    harness (bench_multitool_current.py) calls these runners."""
    import tempfile

    return tempfile.mkdtemp(prefix="wild_run_")


def _jsonl(text):
    """The lines of a JSON-lines stream. Split on "\\n" only: str.splitlines()
    also splits on U+2028, \\x0c and other separators that may sit unescaped
    inside a JSON string, and a real line of code holding one broke the record
    in two -- a crash for Nosey Parker, a silently dropped finding (counted as a
    miss) for TruffleHog and Kingfisher."""
    return text.split("\n")


def _files(tree):
    for root, _dirs, files in os.walk(tree):
        for f in files:
            yield os.path.join(root, f)


def run_autopilot(tree, subject, condition):
    """The subject's scanner, in a subprocess so two versions never share one
    import of `app`."""
    paths = {}
    occ = {}
    if condition == "file":
        for line in open(_p("occurrences.jsonl")):
            o = json.loads(line)
            occ[f"s{int(o['id'][1:]):07d}"] = o["path"]
    for fp in _files(tree):
        sid = _sid_of(fp)
        if sid:
            paths[sid] = (fp, occ.get(sid, "app/settings.py"))
    job = os.path.join(_scratch(), "ap_job.json")
    json.dump(paths, open(job, "w"))
    code = (
        "import json,sys,logging; logging.disable(logging.CRITICAL)\n"
        f"sys.path.insert(0, {subject!r})\n"
        "from app.security.enhanced_secrets import scan_diff\n"
        f"paths = json.load(open({job!r}))\n"
        "out = {}\n"
        "for sid, (fp, rel) in paths.items():\n"
        "    text = open(fp, encoding='utf-8', newline='').read()\n"
        "    diff = ''.join('+' + ln + '\\n' for ln in text.split('\\n')[:-1])\n"
        "    out[sid] = sorted({f.pattern_name for f in scan_diff(diff, file_path=rel)})\n"
        "print(json.dumps(out))\n")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    shutil.rmtree(os.path.dirname(job), ignore_errors=True)
    return {k: set(v) for k, v in json.loads(p.stdout).items()}


def run_gitleaks(tree, binary, config=None, subcommand="detect"):
    rep = os.path.join(_scratch(), "gitleaks_report.json")
    if subcommand == "detect":
        cmd = [binary, "detect", "--source", tree, "--no-git"]
    else:
        cmd = [binary, subcommand, tree]
    cmd += ["--report-format", "json", "--report-path", rep, "--no-banner",
            "--log-level", "error"] + (["--config", config] if config else [])
    subprocess.run(cmd, capture_output=True, timeout=14400)
    out = defaultdict(set)
    for f in json.load(open(rep)) or []:
        sid = _sid_of(f.get("File", ""))
        if sid:
            out[sid].add(f.get("RuleID", "?"))
    shutil.rmtree(os.path.dirname(rep), ignore_errors=True)
    return out


def run_trufflehog(tree, binary, runs=3):
    results = []
    for _ in range(runs):
        p = subprocess.run([binary, "filesystem", tree, "--json", "--no-verification",
                            "--no-update"], capture_output=True, text=True, timeout=14400)
        out = defaultdict(set)
        for line in _jsonl(p.stdout):
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if "DetectorName" not in rec:
                continue
            fp = rec.get("SourceMetadata", {}).get("Data", {}).get("Filesystem", {}).get("file", "")
            sid = _sid_of(fp)
            if sid:
                out[sid].add(rec["DetectorName"])
        results.append(out)
    keys = set().union(*results)
    stable = {k: set.intersection(*(r.get(k, set()) for r in results)) for k in keys}
    unstable = sum(len(set.union(*(r.get(k, set()) for r in results)) - stable[k]) for k in keys)
    return stable, unstable


def run_noseyparker(tree, binary):
    ds = os.path.join(_scratch(), "np.ds")
    subprocess.run([binary, "scan", "--datastore", ds, tree, "-q"],
                   capture_output=True, check=True, timeout=14400)
    p = subprocess.run([binary, "report", "--datastore", ds, "--format", "jsonl",
                        "--max-matches=0", "--max-provenance=0", "--suppress-redundant=false"],
                       capture_output=True, text=True, check=True, timeout=14400)
    out = defaultdict(set)
    for line in _jsonl(p.stdout):
        if not line.strip():
            continue
        rec = json.loads(line)
        for m in rec["matches"]:
            for prov in m["provenance"]:
                sid = _sid_of(prov.get("path"))
                if sid:
                    out[sid].add(m["rule_text_id"])
    shutil.rmtree(os.path.dirname(ds), ignore_errors=True)
    return out


def run_kingfisher(tree, binary):
    p = subprocess.run([binary, "scan", tree, "--format", "jsonl", "--no-validate",
                        "--no-dedup", "--no-update-check", "-q"],
                       capture_output=True, text=True, timeout=14400)
    out = defaultdict(set)
    for line in _jsonl(p.stdout):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if "finding" not in rec:
            continue
        sid = _sid_of(rec["finding"].get("path"))
        if sid:
            out[sid].add(rec["rule"]["id"])
    return out, p.returncode, p.stderr[-500:]


def run_detectsecrets(tree, binary):
    p = subprocess.run([binary, "scan", "--all-files", "--no-verify", "."], cwd=tree,
                       capture_output=True, text=True, check=True, timeout=14400)
    out = defaultdict(set)
    for fn, recs in json.loads(p.stdout)["results"].items():
        sid = _sid_of(fn)
        if sid:
            out[sid].update(r["type"] for r in recs)
    return out


def run_trivy(tree, binary, secret_config=None):
    """Trivy's secret scanner. Findings carry the rule's ID (aws-access-key-id,
    github-pat). `secret_config` can disable built-in allow rules: the
    battery's URL contexts use example.com, and Trivy's `examples` allow rule
    drops any line containing "example", which would measure the allowlist,
    not the boundary."""
    cache = _scratch()
    cmd = [binary, "fs", "--scanners", "secret", "--format", "json", "--quiet",
           "--cache-dir", cache, "--skip-db-update", "--offline-scan"]
    if secret_config:
        cmd += ["--secret-config", secret_config]
    p = subprocess.run(cmd + [tree], capture_output=True, text=True, timeout=14400)
    out = defaultdict(set)
    for res in (json.loads(p.stdout or "{}").get("Results") or []):
        sid = _sid_of(res.get("Target", ""))
        if sid:
            out[sid].update(s["RuleID"] for s in res.get("Secrets") or [])
    shutil.rmtree(cache, ignore_errors=True)
    return out


SECRETLINT_DIR = os.environ.get("SECRETLINT_DIR", os.path.join(gl._ROOT, "tools", "secretlint"))


def run_secretlint(tree, batch=2000):
    """secretlint with @secretlint/secretlint-rule-preset-recommend, in
    batches of files (one glob over hundreds of thousands of files exhausts
    node's memory). Findings carry the rule ID of the provider's rule."""
    files = sorted(_files(tree))
    out = defaultdict(set)
    for i in range(0, len(files), batch):
        p = subprocess.run(["npx", "--no-install", "secretlint", "--format", "json",
                            "--no-color", *files[i:i + batch]],
                           cwd=SECRETLINT_DIR, capture_output=True, text=True, timeout=14400)
        for rec in json.loads(p.stdout or "[]"):
            sid = _sid_of(rec.get("filePath", ""))
            if sid:
                out[sid].update(m["ruleId"] for m in rec.get("messages", []))
    return out


def tool_configs():
    """Each scanner configuration measured: (name, kind, run). Studied
    versions are the battery's; current ones are the releases of 2026-12-02."""
    b = os.environ.get("WILD_BIN", os.path.join(gl._ROOT, "bin"))
    cfgs = {
        "autopilot@38b2013": ("autopilot", lambda t, c: run_autopilot(
            t, os.environ["SUBJECT_REPO"], c)),
        "gitleaks@8.21.2": ("gitleaks", lambda t, c: run_gitleaks(
            t, f"{b}/gitleaks-8.21.2", gl.GITLEAKS_TOML)),
        "trufflehog@3.82.13": ("trufflehog", lambda t, c: run_trufflehog(
            t, f"{b}/trufflehog-3.82.13")[0]),
        "noseyparker@0.24.0": ("noseyparker", lambda t, c: run_noseyparker(
            t, f"{b}/noseyparker-0.24.0")),
        "kingfisher@2.11.1": ("kingfisher", lambda t, c: run_kingfisher(
            t, f"{b}/kingfisher-2.11.1")[0]),
        "detectsecrets@1.5.0": ("detectsecrets", lambda t, c: run_detectsecrets(
            t, os.environ.get("DETECT_SECRETS", "detect-secrets"))),
        "gitleaks@8.30.1": ("gitleaks", lambda t, c: run_gitleaks(
            t, f"{b}/gitleaks-8.30.1", None, "dir")),
        "betterleaks@1.10.1": ("gitleaks", lambda t, c: run_gitleaks(
            t, f"{b}/betterleaks-1.10.1", None, "dir")),
        "trufflehog@3.100.1": ("trufflehog", lambda t, c: run_trufflehog(
            t, f"{b}/trufflehog-3.100.1")[0]),
        "kingfisher@2.20.0": ("kingfisher", lambda t, c: run_kingfisher(
            t, f"{b}/kingfisher-2.20.0")[0]),
        # added 2026-12-03; real values are scanned with each tool's defaults
        "trivy@0.77.0": ("trivy", lambda t, c: run_trivy(t, f"{b}/trivy-0.77.0")),
        "secretlint@14.1.0": ("secretlint", lambda t, c: run_secretlint(t)),
    }
    if os.environ.get("SUBJECT_REPO_CURRENT"):
        cfgs["autopilot@current"] = ("autopilot", lambda t, c: run_autopilot(
            t, os.environ["SUBJECT_REPO_CURRENT"], c))
    for name, path in (("gitleaks@8.21.2+R1P", "GL_R1P_CONFIG"),
                       ("gitleaks@8.30.1+R", "GL830_R_CONFIG"),
                       ("betterleaks@1.10.1+R", "BL_R_CONFIG"),
                       # R2P: the alphabet-complement ending (repair_gitleaks.py --release-r2)
                       ("gitleaks@8.30.1+R2P", "GL830_R2P_CONFIG"),
                       ("betterleaks@1.10.1+R2P", "BL_R2P_CONFIG")):
        if os.environ.get(path):
            binary = {"gitleaks@8.21.2+R1P": "gitleaks-8.21.2",
                      "gitleaks@8.30.1+R": "gitleaks-8.30.1",
                      "betterleaks@1.10.1+R": "betterleaks-1.10.1",
                      "gitleaks@8.30.1+R2P": "gitleaks-8.30.1",
                      "betterleaks@1.10.1+R2P": "betterleaks-1.10.1"}[name]
            sub = "detect" if name.startswith("gitleaks@8.21") else "dir"
            cfgs[name] = ("gitleaks", lambda t, c, binary=binary, path=path, sub=sub:
                          run_gitleaks(t, f"{b}/{binary}", os.environ[path], sub))
    # The unmodified source build stands beside its repair: the repair is
    # measured against a build of the same source, which must equal the release.
    for name, var in (("trufflehog@3.82.13+R", "TH_R_BIN"), ("trufflehog@3.100.1+R", "TH100_R_BIN"),
                      ("trufflehog@3.100.1-src", "TH100_SRC_BIN")):
        if os.environ.get(var):
            cfgs[name] = ("trufflehog", lambda t, c, var=var: run_trufflehog(t, os.environ[var])[0])
    return cfgs


def stage_scan(only=None):
    os.makedirs(_p("scans"), exist_ok=True)
    for name, (kind, run) in tool_configs().items():
        if only and name not in only:
            continue
        out_path = _p("scans", f"{name}.json")
        if os.path.exists(out_path):
            print(f"{name}: cached", file=sys.stderr)
            continue
        res, wall = {"kind": kind}, {}
        for c in CONDITIONS:
            t0 = time.perf_counter()
            found = run(_p("trees", c), c)
            wall[c] = round(time.perf_counter() - t0, 1)
            res[c] = {sid: sorted(rules) for sid, rules in found.items() if rules}
        res["wall_s"] = wall
        json.dump(res, open(out_path, "w"))
        print(f"{name}: " + ", ".join(f"{c} {len(res[c])} files with findings ({wall[c]}s)"
                                      for c in CONDITIONS), file=sys.stderr)


# ── analyse ─────────────────────────────────────────────────────────────────
def _kind_label(kind):
    return "gitleaks" if kind == "gitleaks" else kind


def detected(o, kind, rules):
    """A rule naming the occurrence's provider fired."""
    tool = _kind_label(kind)
    return any(bm.label_matches(tid, tool, r) for tid in o["types"] for r in rules)


def _wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return [round((c - h) / d, 4), round((c + h) / d, 4)]


def _cluster_ci(rows, key, n_boot=2000):
    """95% percentile interval of a rate, resampling repositories."""
    by_repo = defaultdict(list)
    for r in rows:
        by_repo[r["repo"]].append(r[key])
    repos = list(by_repo)
    if len(repos) < 2:
        return None
    rng = random.Random(SEED)
    stats = []
    for _ in range(n_boot):
        pick = [by_repo[rng.choice(repos)] for _ in repos]
        n = sum(len(x) for x in pick)
        stats.append(sum(sum(x) for x in pick) / n)
    stats.sort()
    return [round(stats[int(0.025 * n_boot)], 4), round(stats[int(0.975 * n_boot)], 4)]


GITLEAKS_ACCEPTED = rw.GITLEAKS_ACCEPTED  # EOL, quote, whitespace, ';', '|'


def _final_hyphen_share(occ):
    with open(MULTITOOL) as fh:
        pt = json.load(fh)["per_type"]
    adm = [o for o in occ
           if any("trailing_hyphen" in pt.get(t, {}).get("final_char_applicable", ()) for t in o["types"])]
    k = sum(o["last_char"] == "-" for o in adm)
    groups = {o.get("value_group", o["id"]): o["last_char"] == "-" for o in adm}
    return {"occurrences": len(adm), "ending_in_hyphen": k,
            "share": round(k / len(adm), 4) if adm else None, "wilson95": _wilson(k, len(adm)),
            "distinct_values": len(groups), "distinct_values_ending_in_hyphen": sum(groups.values())}


def stage_analyse():
    occ = [json.loads(line) for line in open(_p("occurrences.jsonl"))]
    n_directive = sum(o.get("suppression_directive", False) for o in occ)
    occ = [o for o in occ if not o.get("suppression_directive", False)]
    by_sid = {f"s{int(o['id'][1:]):07d}": o for o in occ}
    out = {"design": __doc__.strip().splitlines()[0],
           "n_occurrences": len(occ),
           "excluded_suppression_directive": n_directive,
           "n_files": len({o["blob"] for o in occ}),
           "n_repositories": len({o["repo"] for o in occ}),
           "n_providers": len({p for o in occ for p in o["providers"]}),
           "n_distinct_values": len({o.get("value_group", o["id"]) for o in occ}),
           "n_by_anchor": dict(Counter(o.get("anchor", "prefix") for o in occ)),
           "follow_classes": dict(Counter(o["follow"] for o in occ).most_common()),
           # The character classes Gitleaks 8.21.2's terminator group accepts;
           # later tables differ in '|' and in escape sequences (see the paper).
           "share_follow_outside_gitleaks_8_21_2_terminator": round(
               sum(o["follow"] not in GITLEAKS_ACCEPTED for o in occ) / len(occ), 4),
           "share_test_or_doc_path": round(sum(o["test_or_doc_path"] for o in occ) / len(occ), 4),
           "last_char_hyphen": sum(o["last_char"] == "-" for o in occ),
           # The battery assumed a uniform final character (1 in 64 for a
           # 64-symbol tail). Measured here on real values instead: among
           # occurrences of a type whose format admits a final hyphen, the
           # share that end in one.
           "final_hyphen_where_admitted": _final_hyphen_share(occ),
           "tools": {}}
    scans = {}
    for fn in sorted(os.listdir(_p("scans"))):
        if fn.endswith(".json") and not fn.startswith("_"):
            scans[fn[:-5]] = json.load(open(_p("scans", fn)))
    # A source build stands in for its release only if the two agree.
    out["build_vs_release"] = {
        name: {c: sum(set(res.get(c, {}).get(sid, [])) != set(scans[name[:-4]].get(c, {}).get(sid, []))
                      for sid in by_sid)
               for c in CONDITIONS}
        for name, res in scans.items() if name.endswith("-src") and name[:-4] in scans}
    for name, res in scans.items():
        kind = res["kind"]
        rows = []
        for sid, o in by_sid.items():
            ctl = detected(o, kind, res["control"].get(sid, []))
            if not ctl:
                continue
            rows.append({"repo": o["repo"], "follow": o["follow"],
                         "anchor": o.get("anchor", "prefix"),
                         "language": o.get("language") or file_language(o["path"]),
                         "provider": o["providers"][0],
                         "providers": o["providers"],
                         "value_group": o.get("value_group", o["id"]),
                         "hyphen": o["last_char"] == "-",
                         "test_or_doc_path": o["test_or_doc_path"],
                         "line": int(detected(o, kind, res["line"].get(sid, []))),
                         "file": int(detected(o, kind, res["file"].get(sid, []))),
                         # None: the value ends its line; there is no character to change.
                         "follow_edit": (None if o["follow"] == "EOL" else
                                         int(detected(o, kind, res.get("follow", {}).get(sid, [])))),
                         "lead_swap": int(detected(o, kind, res.get("lead", {}).get(sid, [])))})
        n_cov = len(rows)
        miss = [r for r in rows if not r["line"]]
        by_follow = {}
        for cls, n in Counter(r["follow"] for r in rows).most_common():
            sub = [r for r in rows if r["follow"] == cls]
            k = sum(1 - r["line"] for r in sub)
            by_follow[cls] = {"n": n, "context_misses": k, "rate": round(k / n, 4),
                              "wilson95": _wilson(k, n)}
        acc = [r for r in rows if r["follow"] in GITLEAKS_ACCEPTED]
        rej = [r for r in rows if r["follow"] not in GITLEAKS_ACCEPTED]
        for r in rows:
            r["miss"] = 1 - r["line"]
        hy = [r for r in rows if r["hyphen"]]
        # Where the cause of each context miss lies. The one-character edit
        # is tried first: a miss it restores was caused by the character
        # after the value, whatever the text before it is.
        cause = Counter()
        restored_by_class = defaultdict(lambda: [0, 0])  # follow class -> [misses, restored]
        for r in miss:
            if r["follow_edit"] is None:
                cause["value_ends_line" + ("_lead_restores" if r["lead_swap"] else "")] += 1
            elif r["follow_edit"]:
                cause["following_character"] += 1
            elif r["lead_swap"]:
                cause["text_before_value"] += 1
            else:
                cause["neither_side_alone"] += 1
            if r["follow_edit"] is not None:
                restored_by_class[r["follow"]][0] += 1
                restored_by_class[r["follow"]][1] += r["follow_edit"]
        # Which providers the misses come from, and how sure the causal
        # share is when values from one repository are not independent.
        miss_prov = Counter(p for r in miss for p in r["providers"])
        cov_prov = Counter(p for r in rows for p in r["providers"])
        editable = [r for r in miss if r["follow_edit"] is not None]
        for r in editable:
            r["restored"] = r["follow_edit"]
        # Robustness. The effect must not hinge on one provider: the rate with
        # each of the five commonest providers among the misses left out, and
        # an interval that resamples providers instead of repositories.
        def rate(rs):
            return round(sum(r["miss"] for r in rs) / len(rs), 4) if rs else None
        top = [p for p, _ in miss_prov.most_common(5)]
        robustness = {
            "rate_without_provider": {p: rate([r for r in rows if p not in r["providers"]]) for p in top},
            "rate_without_top_two_providers": rate([r for r in rows if not set(top[:2]) & set(r["providers"])]),
            "provider_cluster95": _cluster_ci([{**r, "repo": r["provider"]} for r in rows], "miss")
            if n_cov > 1 else None,
            "by_language": {lang: {"covered": n, "context_misses": sum(r["miss"] for r in rows if r["language"] == lang)}
                            for lang, n in Counter(r["language"] for r in rows).most_common(12)}}
        out["tools"][name] = {
            "kind": kind,
            "robustness": robustness,
            # Each value counted once: covered in control is a property of the
            # value alone, and a value has a context miss if any of its lines does.
            "distinct_values": {"covered": len({r["value_group"] for r in rows}),
                                "with_context_miss": len({r["value_group"] for r in miss}),
                                "with_context_miss_outside_test_paths": len(
                                    {r["value_group"] for r in miss if not r["test_or_doc_path"]})},
            "context_misses_by_provider": {
                p: {"misses": k, "covered": cov_prov[p],
                    "outside_test_paths": sum(1 for r in miss if p in r["providers"]
                                              and not r["test_or_doc_path"]),
                    "by_follow": dict(Counter(r["follow"] for r in miss
                                              if p in r["providers"]).most_common(6))}
                for p, k in miss_prov.most_common()},
            "follow_edit_restored_share": (
                {"n": len(editable), "restored": sum(r["restored"] for r in editable),
                 "share": round(sum(r["restored"] for r in editable) / len(editable), 4),
                 "cluster95": _cluster_ci(editable, "restored") if len(editable) > 1 else None}
                if editable else None),
            "covered_in_control": n_cov,
            "context_misses": len(miss),
            "context_miss_rate": round(len(miss) / n_cov, 4) if n_cov else None,
            "context_miss_rate_cluster95": _cluster_ci(rows, "miss") if n_cov else None,
            "by_follow": by_follow,
            "terminator_split": {
                "accepted": {"n": len(acc), "misses": sum(r["miss"] for r in acc),
                             "rate": round(sum(r["miss"] for r in acc) / len(acc), 4) if acc else None},
                "rejected": {"n": len(rej), "misses": sum(r["miss"] for r in rej),
                             "rate": round(sum(r["miss"] for r in rej) / len(rej), 4) if rej else None,
                             "cluster95": _cluster_ci(rej, "miss") if len(rej) > 1 else None}},
            "hyphen_terminated": {"n": len(hy), "misses": sum(r["miss"] for r in hy)},
            "outside_test_or_doc_paths": {
                "n": sum(not r["test_or_doc_path"] for r in rows),
                "context_misses": sum(r["miss"] for r in rows if not r["test_or_doc_path"])},
            "cause_of_context_misses": dict(cause),
            # self-identifying formats against keyword-anchored ones
            "by_anchor": {k: {"covered": sum(r["anchor"] == k for r in rows),
                              "context_misses": sum(r["anchor"] == k for r in miss),
                              "restored_by_edit": sum(1 for r in miss if r["anchor"] == k and r["follow_edit"]),
                              "with_following_character": sum(1 for r in miss if r["anchor"] == k
                                                              and r["follow_edit"] is not None)}
                          for k in ("prefix", "keyword")},
            "follow_edit_by_class": {k: {"misses": m, "restored_by_edit": s}
                                     for k, (m, s) in sorted(restored_by_class.items(),
                                                             key=lambda kv: -kv[1][0])},
            # The interventions must not themselves cost a detection: on a
            # line the tool detects, changing one side should change nothing.
            "intervention_side_effects": {
                "follow_edit_loses_a_line_detection": sum(
                    r["line"] and r["follow_edit"] == 0 for r in rows),
                "lead_swap_loses_a_line_detection": sum(r["line"] and not r["lead_swap"] for r in rows)},
            "file_name_effect": {"line_detected": sum(r["line"] for r in rows),
                                 "file_detected": sum(r["file"] for r in rows),
                                 "lost_by_file_name": sum(r["line"] and not r["file"] for r in rows),
                                 "gained_by_file_name": sum(r["file"] and not r["line"] for r in rows)},
            "wall_s": res.get("wall_s"),
        }
    # Each repair against the build it repairs, on every value: what it gains
    # and what it loses, per condition. A repair that only widens may lose
    # nothing; a value it gains in `control` is one the unrepaired scanner
    # misses even in the canonical line -- a defect in the value, which no
    # context comparison can show (a final hyphen before the closing quote).
    pairs = {"gitleaks@8.21.2+R1P": "gitleaks@8.21.2", "gitleaks@8.30.1+R": "gitleaks@8.30.1",
             "gitleaks@8.30.1+R2P": "gitleaks@8.30.1", "betterleaks@1.10.1+R": "betterleaks@1.10.1",
             "betterleaks@1.10.1+R2P": "betterleaks@1.10.1",
             "trufflehog@3.100.1+R": "trufflehog@3.100.1-src", "autopilot@current": "autopilot@38b2013"}
    out["repair_vs_base"] = {}
    for rep, base in pairs.items():
        if rep not in scans or base not in scans:
            continue
        kind = scans[rep]["kind"]
        rec = {"base": base}
        for c in ("control", "line"):
            gained, lost = Counter(), Counter()
            for sid, o in by_sid.items():
                a = detected(o, kind, scans[base][c].get(sid, []))
                b = detected(o, kind, scans[rep][c].get(sid, []))
                if b and not a:
                    gained["hyphen" if o["last_char"] == "-" else o["follow"]] += 1
                elif a and not b:
                    lost[o["follow"]] += 1
            rec[c] = {"gained": sum(gained.values()), "lost": sum(lost.values()),
                      "gained_by": dict(gained.most_common(8)), "lost_by": dict(lost.most_common(8))}
        out["repair_vs_base"][rep] = rec
    print(json.dumps(out, indent=2))


SEARCH_DATES = "2026-12-02 to 2026-12-03"


def stage_corpus_stats(dest):
    """Aggregate counts of corpus construction (search, fetch, extract) for
    the paper: no value, no repository, no path."""
    log = [json.loads(line) for line in open(_p("search_log.jsonl"))]
    ok_pages = {(r["prefix"], r["page"]) for r in log if not r.get("error")}
    err_pages = {(r["prefix"], r["page"]) for r in log if r.get("error")}
    man = [json.loads(line) for line in open(_p("manifest.jsonl"))]
    status = json.load(open(_p("fetch_status.json")))["per_blob"]
    ex = json.load(open(_p("extract_status.json")))
    out = {"design": "Corpus construction of the real-value study (bench_wild_literals.py "
                     "search/fetch/extract), aggregate counts only",
           "search_date": SEARCH_DATES,
           "n_prefixes_searched": len({r["prefix"] for r in log}),
           "n_search_requests": len(log),
           "n_search_errors": sum(1 for r in log if r.get("error")),
           "n_search_pages_unresolved": len(err_pages - ok_pages),
           "max_pages_per_prefix": max(r["page"] for r in log),
           "n_files_in_manifest": len(man),
           "n_repositories_in_manifest": len({r["repo"] for r in man}),
           "fetch_status": dict(Counter(status.get(r["blob"], "missing") for r in man)),
           "extract": {"n_occurrences_before_directive_exclusion": ex["n_occurrences"],
                       "skipped": ex["skipped"],
                       "n_files_with_occurrence": ex["n_files_with_occurrence"]}}
    with open(dest, "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=False)
        fh.write("\n")


def stage_export(dest):
    """Per-occurrence records for re-analysis, safe to publish: no value, no
    hash of one, and no repository, commit, path or line number -- nothing
    that locates a credential. Each scanner's outcome is one character per
    condition (CONDITIONS order): 1 detected under a rule naming the
    provider, 0 not, - no file in that condition (follow, when the value ends
    its line)."""
    import gzip

    occ = [json.loads(line) for line in open(_p("occurrences.jsonl"))]
    scans = {fn[:-5]: json.load(open(_p("scans", fn))) for fn in sorted(os.listdir(_p("scans")))
             if fn.endswith(".json") and not fn.startswith("_")}
    with gzip.open(dest, "wt") as fh:
        for o in occ:
            sid = f"s{int(o['id'][1:]):07d}"
            rec = {"id": o["id"], "anchor": o.get("anchor", "prefix"),
                   "language": o.get("language"),
                   "providers": o["providers"], "types": o["types"],
                   "follow": o["follow"], "precede": o["precede"],
                   "ends_in_hyphen": o["last_char"] == "-", "length": o["length"],
                   "test_or_doc_path": o["test_or_doc_path"],
                   "suppression_directive": o.get("suppression_directive", False),
                   "value_group": o.get("value_group"), "n_copies": o["n_copies"],
                   "n_repos": o["n_repos"], "outcomes": {}}
            for name, res in scans.items():
                rec["outcomes"][name] = "".join(
                    "-" if c == "follow" and o["follow"] == "EOL" else
                    str(int(detected(o, res["kind"], res[c].get(sid, [])))) for c in CONDITIONS)
            fh.write(json.dumps(rec) + "\n")
    print(f"exported {len(occ)} occurrences x {len(scans)} scanners to {dest}", file=sys.stderr)


def stage_clean():
    for d in ("files", "trees"):
        shutil.rmtree(_p(d), ignore_errors=True)
    for f in ("values.jsonl",):
        if os.path.exists(_p(f)):
            os.remove(_p(f))


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else ""
    fns = {"search": stage_search, "fetch": stage_fetch, "extract": stage_extract,
           "build": stage_build, "analyse": stage_analyse, "clean": stage_clean,
           "scan": lambda: stage_scan(sys.argv[2:] or None),
           "export": lambda: stage_export(sys.argv[2]),
           "corpus-stats": lambda: stage_corpus_stats(sys.argv[2])}
    if stage not in fns:
        sys.exit(__doc__)
    fns[stage]()
