#!/usr/bin/env python3
"""Keep Botany's AA-Index column an exact copy of Artificial Analysis's live Intelligence Index.

Why this exists: AA re-versions its index every few months (v4.0 Jan, v4.1 Jun 16, v4.3 Sep 22 2026) and every
re-version re-scores every model non-linearly. When the numbers were LLM-researched and pinned to one version,
the leaderboard froze on a dead scale (Sep 2026: Fable 5.1 shown at 66 vs AA's live 53, Opus 5.5 missing).
So the LLM no longer writes AA numbers; this script copies them.

Source: AA's leaderboard page embeds the full model dataset its table renders (Next.js flight data). Every value
the page DISPLAYS is cross-checked against the embedded floats before anything is written. AA lists each model
once per effort setting (max / xhigh / high ...); Botany shows one number per model, the best variant, rounded
half-up exactly like AA's table.

  python3 scripts/aa_sync.py                 check only (default): report drift, write nothing
  python3 scripts/aa_sync.py --sync          same-scale upkeep, run by update.sh after every merge: fills missing
                                             values, mirrors re-scores, drops values AA doesn't list. REFUSES
                                             (exit 2) when AA has re-versioned, so scales can never mix.
  python3 scripts/aa_sync.py --rebase        the manual step after AA re-versions: rewrites the whole column onto
                                             AA's current version and stamps data/meta.json aaScale.
  --dry-run                                  with --sync/--rebase: print the plan, write nothing.
  --allow-drops                              accept a plan that removes more AA values than the drop guard allows
                                             (only after checking why AA stopped listing those models).

COPIED columns (Oct 16 2026): besides the index, AA runs some benchmarks itself on one harness for every lab. Those are
copied the same way into keys ending " (AA)" (never researched; merge.py drops any LLM write to them): today
"Terminal-Bench 4.0 (AA)" from AA's terminalBench40, the best variant per model, as a percent to 1 decimal. The version is
in the field name, so a new Terminal-Bench version is a new column, never a rescale; if AA stops publishing a field,
the drop guard refuses the run like any other mass drop.

Version: read off the leaderboard page; since Oct 6 2026 that page no longer names it, so the methodology page
(METHOD_URL) is read instead. Neither naming it = "version?" and the mass-shift guard stands in.

Exit: 0 ok · 1 fetch/parse failure (nothing written) · 2 refused, nothing written: AA re-versioned vs meta.aaScale
(run --rebase), or the plan would drop too many existing values (AA-SYNC REFUSED; see DROP_GUARD).
"""
import json, math, os, re, sys, urllib.request
from datetime import datetime
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
URL = "https://artificialanalysis.ai/leaderboards/models"
METHOD_URL = "https://artificialanalysis.ai/methodology/intelligence-benchmarking"   # still names the version
VERSION_RE = re.compile(r"Intelligence Index v(\d+\.\d+)")
# (Botany key, AA field holding a 0-1 fraction; dots walk into nested objects). AA moved this one from a top-level
# `terminalBench40` into `scores["terminalbench-4-0"]` around Oct 28 2026: same numbers (36 of 36 matched on Nov 10).
COPIED = [("Terminal-Bench 4.0 (AA)", "scores.terminalbench-4-0")]
# Every --rebase first saves the outgoing scale's scores here (Nov 10 2026, his ask): the app converts them onto the
# current scale and draws them as hollow points, so a re-version no longer wipes the AA chart's history.
HISTORY = "aa_history.json"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
KEY = "AA-Index"
AA_KEY_RE = re.compile(r"aa[ -]?index|intelligence index", re.I)   # mirrors index.html benchOf('aa')
MIN_SCORED, MIN_CHECKED = 50, 50                                   # sanity floors for a trustworthy parse
# (Oct 16 2026: AA's page shrank from ~690 embedded models to the ~270 its table shows; every one is still cross-checked)
# (Oct 28 2026: v5.0 launched scoring only 77 variants; the old 200 floor read that as a broken parse, so the RESCALE
# alarm never fired. The floor only has to catch a gutted parse; the every-displayed-row cross-check does the rest.)
# Drop guard: a run may remove existing AA values from at most max(5, 10% of scored models). If AA renames its models
# (Sep 28 skeptic: every name prefixed with its lab), nothing matches and --sync would commit 111 -> 0 values; the
# rescale guard didn't see it because it only counts values that MOVE, not values that vanish.
DROP_GUARD_MIN, DROP_GUARD_FRAC = 5, 0.10
# KEEP-LAST (Oct 16 2026): AA stopped embedding retired models (GPT-4, Claude 3, o1, GPT-5 ...). Absent from the page is
# not unscored: on the pinned version a model AA no longer lists keeps its last synced value (merge.py drops every LLM
# write to the column, so a value here was synced). Only --rebase drops them: their values are on the old scale.
# The Sep 28 rename protection is now a match floor: --sync refuses when fewer than MATCH_FLOOR of the scored Botany
# models match anything on AA's page (a lab-prefix rename matches ~none; the trimmed page matched 61 of 122).
MATCH_FLOOR = 0.25

# Botany name -> AA base name, only where normalized names genuinely differ. Keep this short and explicit.
ALIASES = {
    "Gemini 3.1 Pro": "Gemini 3.1 Pro Preview",   # AA only ever listed the preview entry
    "Grok 4.20 Beta": "Grok 4.20 0309 v2",        # Botany's entry covers the line through the 0309 v2 reasoning variant
    "Mistral Large 4": "Mistral Large 4 Preview", # AA scored the preview (Oct 2026); weights land Oct 31
}
LAB_PREFIXES = {"meta", "ibm", "nvidia", "google", "openai", "xai", "anthropic", "alibaba", "microsoft",
                "amazon", "mistral", "cohere", "tencent", "baidu", "xiaomi", "zhipu", "moonshot"}
EFFORT_RE = re.compile(r"\s*\((?=[^()]*\b(?:max|xhigh|high|medium|low|minimal|non-reasoning|reasoning|"
                       r"with fallback|thinking|effort)\b)[^()]*\)\s*$", re.I)


def load(name):
    with open(os.path.join(DATA, name)) as f:
        return json.load(f)


def save(name, obj):
    """Same bytes as merge.py's dumps(), written atomically (tmp + os.replace): a crash or a serialization error
    mid-write leaves the old file whole instead of a truncated models.json (Sep 28 skeptic #8)."""
    path = os.path.join(DATA, name)
    tmp = os.path.join(DATA, ".%s.%d.tmp" % (name, os.getpid()))
    try:
        with open(tmp, "w") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def half_up(x):
    return int(math.floor(x + 0.5))


def norm(name):
    return " ".join(re.sub(r"[^0-9a-z.]+", " ", (name or "").lower()).split())


def base_name(short):
    prev = None
    while prev != short:
        prev, short = short, EFFORT_RE.sub("", short)
    return short.strip()


# ---------------------------------------------------------------- fetch + parse
def fetch(url=URL):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=45) as r:
        return r.read().decode("utf-8", "replace")


def _array_end(text, start):
    """Index just past the JSON array that opens at text[start] ('['): string-aware bracket matching."""
    depth, instr, esc = 0, False, False
    for j in range(start, len(text)):
        c = text[j]
        if instr:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                instr = False
        elif c == '"':
            instr = True
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return j + 1
    raise ValueError("unterminated array")


class _Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell, self.in_tbody = [], None, None, False

    def handle_starttag(self, tag, attrs):
        if tag == "tbody":
            self.in_tbody = True
        elif tag == "tr" and self.in_tbody:
            self.row = []
        elif tag == "td" and self.row is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif tag == "tbody":
            self.in_tbody = False

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def parse(html):
    """-> (aa_models, version_or_None, stats). Raises ValueError when the page can't be trusted."""
    flight = "".join(json.loads(m.group(1)) for m in
                     re.finditer(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', html))
    best, pos, opener = None, 0, re.compile(r'\[\{"(?:slug|id)":"')   # AA's rows led with "slug" until Nov 2026, then "id"
    while True:                           # linear: scan each slug-object array once; skip past the model list
        m = opener.search(flight, pos)
        if not m:
            break
        pos = m.end()                     # a non-model array may still nest model arrays: keep scanning inside it
        try:
            e = _array_end(flight, m.start())
            arr = json.loads(flight[m.start():e])
        except ValueError:                # json.JSONDecodeError subclasses ValueError
            continue
        if isinstance(arr, list) and arr and isinstance(arr[0], dict) and "intelligenceIndex" in arr[0]:
            if best is None or len(arr) > len(best):
                best = arr
            pos = e
    if not best:
        raise ValueError("no embedded model array with intelligenceIndex")
    scored = [m for m in best if isinstance(m.get("intelligenceIndex"), (int, float))]

    t = _Table()
    t.feed(html)
    by_short = {}
    for m in scored:
        by_short.setdefault(m.get("shortName"), []).append(m)
        rel = (m.get("release") or {}).get("name") if isinstance(m.get("release"), dict) else None
        if rel:                           # Nov 2026 table: one row per variant, labelled "<release name> <suffix>"
            by_short.setdefault(" ".join((rel + " " + (m.get("suffix") or "")).split()), []).append(m)
    checked, bad = 0, []
    for row in t.rows:
        # the index sat in column 4 until Nov 2026 (name, creator, context, index); now it is column 2 (name, index, cost)
        col = 3 if len(row) >= 4 and re.match(r"^\d+\*?$", row[3]) and not re.match(r"^\d+\*?$", row[1]) else \
              1 if len(row) >= 2 and re.match(r"^\d+\*?$", row[1]) else None
        if col is None:
            continue
        shown, est = int(row[col].rstrip("*")), row[col].endswith("*")
        cands = by_short.get(row[0], [])
        checked += 1
        if not any(half_up(c["intelligenceIndex"]) == shown and bool(c.get("intelligenceIndexIsEstimated")) == est
                   for c in cands):
            bad.append(row[0])
    if len(scored) < MIN_SCORED or checked < MIN_CHECKED or bad:
        raise ValueError("untrustworthy parse: %d scored, %d displayed rows checked, %d mismatched %s"
                         % (len(scored), checked, len(bad), bad[:5]))
    return scored, page_version(html), {"scored": len(scored), "checked": checked}


def page_version(html):
    """-> the highest "Intelligence Index vX.Y" a page names, or None."""
    vers = VERSION_RE.findall(html)
    return ("v" + max(vers, key=lambda v: tuple(map(int, v.split("."))))) if vers else None


# ---------------------------------------------------------------- mapping
def group(aa_models):
    """norm(base name) -> {'value', 'est', 'base', 'variants'} keeping the best variant per model."""
    g = {}
    for m in aa_models:
        base = base_name(m.get("shortName") or m.get("name") or "")
        k = norm(base)
        v = float(m["intelligenceIndex"])
        cur = g.get(k)
        if cur is None or v > cur["raw"]:
            g[k] = {"raw": v, "value": half_up(v), "est": bool(m.get("intelligenceIndexIsEstimated")),
                    "base": base, "creator": m.get("modelCreatorName"), "variants": (cur or {}).get("variants", [])}
        g[k]["variants"].append(m.get("shortName"))
    return g


def match(models, groups):
    """-> ({botany name: group}, [(botany name, reason)] unmatched-with-old-value, conflicts)."""
    hits, claimed, conflicts = {}, {}, []
    exact = {}
    for m in models:
        k = norm(ALIASES.get(m["name"], m["name"]))
        if k in groups:
            exact[m["name"]] = k
    for m in models:
        name = m["name"]
        k = exact.get(name)
        if k is None:
            toks = norm(name).split()
            if len(toks) > 1 and toks[0] in LAB_PREFIXES:
                k2 = " ".join(toks[1:])
                if k2 in groups and k2 not in exact.values():
                    k = k2
        if k is None:
            continue
        if k in claimed:
            conflicts.append((name, claimed[k], groups[k]["base"]))
            continue
        claimed[k] = name
        hits[name] = groups[k]
    return hits, conflicts


def plan(models, groups, rebase=False):
    hits, conflicts = match(models, groups)
    changes = []                                     # (name, old, new)
    for m in models:
        b = m.get("benchmarks") or {}
        olds = {k: v for k, v in b.items() if AA_KEY_RE.search(k)}
        old = olds.get(KEY)
        g = hits.get(m["name"])
        new = g["value"] if g else (None if rebase else old)      # KEEP-LAST unless the scale is being replaced
        stray = [k for k in olds if k != KEY]         # any other AA-like key would win benchOf()'s max()
        if old != new or stray:
            changes.append((m["name"], old, new, stray))
    return hits, conflicts, changes


def field_value(m, field):
    """-> m[a][b]... for a dotted field path, or None."""
    for part in field.split("."):
        m = m.get(part) if isinstance(m, dict) else None
    return m


def snapshot_history(models, scale, new_scale, when):
    """Record every model's score on the outgoing scale in HISTORY (one entry per scale, replaced if re-run).
    -> number of scores saved."""
    try:
        hist = load(HISTORY)
    except (OSError, ValueError):
        hist = {}
    if not isinstance(hist, dict) or not isinstance(hist.get("scales"), list):
        hist = {"note": "AA Intelligence Index scores on retired scale versions, saved by scripts/aa_sync.py at each "
                        "--rebase. The app converts them onto the current scale (hollow chart points). Never hand-edit.",
                "scales": []}
    values = {m["name"]: m["benchmarks"][KEY] for m in models
              if isinstance(m.get("name"), str) and isinstance((m.get("benchmarks") or {}).get(KEY), (int, float))}
    hist["scales"] = [e for e in hist["scales"] if not (isinstance(e, dict) and e.get("scale") == scale)]
    hist["scales"].append({"scale": scale, "replacedBy": new_scale, "at": when, "values": values})
    save(HISTORY, hist)
    return len(values)


def field_groups(aa_models, field):
    """norm(base name) -> the best 0-1 value of one AA field across a model's effort variants."""
    g = {}
    for m in aa_models:
        v = field_value(m, field)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
            continue
        k = norm(base_name(m.get("shortName") or m.get("name") or ""))
        g[k] = max(g.get(k, -1.0), float(v))
    return g


def plan_copied(models, hits, aa_models, key, field):
    """Changes for one COPIED column, matched through the index's own hits (same names, same conflicts). KEEP-LAST:
    a model AA doesn't list (or doesn't score on this field) keeps its value; the field's version is in its name."""
    fg, changes = field_groups(aa_models, field), []
    for m in models:
        old = (m.get("benchmarks") or {}).get(key)
        g = hits.get(m["name"])
        raw = fg.get(norm(g["base"])) if g else None
        new = round(100 * raw, 1) if raw is not None else old
        if old != new:
            changes.append((m["name"], old, new, []))
    return changes, len(fg)


def valued_after(models, key, changes):
    """-> how many models hold a value for key once changes are applied."""
    new = {n: v for n, _o, v, _s in changes}
    return sum(1 for m in models if (new[m["name"]] if m["name"] in new else (m.get("benchmarks") or {}).get(key)) is not None)


def apply(models, changes, key=KEY):
    by = {m["name"]: m for m in models}
    for name, _old, new, stray in changes:
        b = by[name].setdefault("benchmarks", {})
        for k in stray:
            b.pop(k, None)
        if new is None:
            b.pop(key, None)
        else:
            b[key] = new


def main(argv):
    bad = [a for a in argv if a not in ("--check", "--sync", "--rebase", "--dry-run", "-v", "--allow-drops")]
    if bad:    # a typo'd flag (e.g. "--sync --dry-rn") must never fall through to a real write
        print("aa-sync: unknown argument %s; usage: aa_sync.py [--check|--sync|--rebase] [--dry-run] [-v] "
              "[--allow-drops]. Nothing done." % " ".join(bad))
        return 64
    mode = "--rebase" if "--rebase" in argv else "--sync" if "--sync" in argv else "--check"
    dry = "--dry-run" in argv or mode == "--check"
    verbose = "-v" in argv or dry
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        aa, version, stats = parse(fetch())
    except Exception as e:                            # network, block, layout change: never write on doubt
        print("%s aa-sync: SKIPPED (%s) — nothing written" % (stamp, str(e)[:200]))
        return 1
    vsrc = ""
    if version is None:                               # the leaderboard stopped naming it (Oct 6 2026)
        try:
            version = page_version(fetch(METHOD_URL))
            vsrc = " via methodology page" if version else ""
        except Exception:
            version = None
    meta = load("meta.json")
    pinned = meta.get("aaScale")
    doc = load("models.json")
    models = doc["models"]
    groups = group(aa)
    hits, conflicts, changes = plan(models, groups, rebase=(mode == "--rebase"))

    # rescale guard: a version change (or, when the page stops naming its version, a mass shift) must never
    # be mirrored piecemeal — that is exactly how two scales end up on one leaderboard.
    moved = [(n, o, v) for n, o, v, _ in changes if o is not None and v is not None and abs(o - v) >= 3]
    valued = sum(1 for m in models if (m.get("benchmarks") or {}).get(KEY) is not None)
    mass_shift = valued >= 10 and len(moved) >= 0.25 * valued
    rescaled = (version is not None and version != pinned) or (version is None and mass_shift) or not pinned
    added = [c for c in changes if c[1] is None and c[2] is not None]
    dropped = [c for c in changes if c[1] is not None and c[2] is None]
    rescored = [c for c in changes if c[1] is not None and c[2] is not None and c[1] != c[2]]
    copied, gone_fields = [], []
    for key, field in COPIED:
        ch, n_aa = plan_copied(models, hits, aa, key, field)
        copied.append((key, ch))
        if not n_aa:
            gone_fields.append("%s (AA field %s)" % (key, field))
    summary = ("%s aa-sync %s: AA %s%s (pinned %s) · %d AA models scored, %d displayed rows cross-checked · "
               "Botany matched %d · %d re-scored, %d added, %d dropped%s%s"
               % (stamp, mode[2:], version or "version?", vsrc, pinned or "none", stats["scored"], stats["checked"],
                  len(hits), len(rescored), len(added), len(dropped),
                  " · %d name conflicts" % len(conflicts) if conflicts else "",
                  "".join(" · %s: %d valued, %d changed" % (k, valued_after(models, k, ch), len(ch)) for k, ch in copied)))
    if verbose:
        for n, o, v, s in sorted(changes, key=lambda c: -(c[2] if c[2] is not None else -1)):
            print("   %-38s %6s -> %-5s%s" % (n[:38], o, v, ("  (drops %s)" % s) if s else ""))
        for c in conflicts:
            print("   CONFLICT: %r and %r both map to AA %r (first kept)" % (c[1], c[0], c[2]))
        top = sorted(groups.values(), key=lambda g: -g["raw"])[:25]
        matched_bases = {id(g) for g in hits.values()}
        miss = ["%s (%d)" % (g["base"], g["value"]) for g in top if id(g) not in matched_bases]
        if miss:
            print("   AA top-25 with no Botany model: " + ", ".join(miss))
    if rescaled and mode != "--rebase":
        print(summary)
        print("%s aa-sync: RESCALE — Artificial Analysis is on %s, Botany is pinned to %s%s. Nothing written. "
              "Fix: python3 scripts/aa_sync.py --rebase --dry-run, review, then --rebase (add --allow-drops if it "
              "refuses on drops)"
              % (stamp, version or "an unannounced scale", pinned or "nothing",
                 "" if version else " (%d of %d values would move 3+ points)" % (len(moved), valued)))
        return 2
    if mode == "--rebase" and not version:
        print(summary)
        print("%s aa-sync: can't read AA's index version off the page — refusing to stamp a scale." % stamp)
        return 1
    limit = max(DROP_GUARD_MIN, DROP_GUARD_FRAC * valued)
    if len(dropped) > limit and "--allow-drops" not in argv:
        print(summary)
        names = [n for n, _o, _v, _s in dropped]
        print("%s AA-SYNC REFUSED: would drop %d scores (limit %d of %d scored) — nothing written. Would drop: %s%s. "
              "If AA really renamed/delisted these: python3 scripts/aa_sync.py %s --allow-drops"
              % (stamp, len(dropped), int(limit), valued, ", ".join(names[:20]),
                 " (+%d more)" % (len(names) - 20) if len(names) > 20 else "", mode))
        return 2
    if mode != "--rebase" and valued >= 10 and len(hits) < MATCH_FLOOR * valued and "--allow-drops" not in argv:
        print(summary)                                # AA renamed its models: keep-last would freeze the column silently
        unmatched = [m["name"] for m in models if (m.get("benchmarks") or {}).get(KEY) is not None and m["name"] not in hits]
        print("%s AA-SYNC REFUSED: matched only %d of %d scored Botany models (AA renamed its models?) — nothing written. "
              "Unmatched: %s%s. If AA really renamed/delisted these: python3 scripts/aa_sync.py --sync --allow-drops"
              % (stamp, len(hits), valued, ", ".join(unmatched[:20]),
                 " (+%d more)" % (len(unmatched) - 20) if len(unmatched) > 20 else ""))
        return 2
    for g in gone_fields:
        print("%s aa-sync: WARNING — AA's page no longer has %s; its values are kept, new models get none" % (stamp, g))
    if verbose:
        for key, ch in copied:
            for n, o, v, _s in ch:
                print("   %-38s %6s -> %-5s  (%s)" % (n[:38], o, v, key))
    print(summary)
    any_copied = any(ch for _k, ch in copied)
    if dry or not changes and not any_copied and (mode != "--rebase" or pinned == version):
        return 0
    if mode == "--rebase" and pinned and version and pinned != version:   # before the old scores are overwritten
        n = snapshot_history(models, pinned, version, datetime.now().strftime("%Y-%m-%d"))
        print("%s aa-sync: saved %d %s scores to data/%s" % (stamp, n, pinned, HISTORY))
    apply(models, changes)
    for key, ch in copied:
        apply(models, ch, key)
    save("models.json", doc)
    if mode == "--rebase":
        meta["aaScale"] = version
        meta["aaRebasedAt"] = datetime.now().strftime("%Y-%m-%d")
        save("meta.json", meta)
        print("%s aa-sync: column rebased onto %s and pinned in meta.json" % (stamp, version))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
