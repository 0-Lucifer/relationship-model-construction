"""
Score the relationship labels of app.py against the independent oracle.

The oracle, not the system, decides who gets tested: for each sampled root it
lists everyone within four hops plus all blood kin out to second cousins, and
works out the true relations from the CSV. Two things are then scored.

  pair endpoint   /api/relationship/<a>/<b> in both directions
                  (shortestPath + _classify_relationship)
  family tree     /api/family-tree/<nid> (_label_from_path), for label accuracy
                  and for completeness: did the tree return every relative it
                  is designed to show, and nobody it is designed to leave out.

Roots are sampled per generation with a seed. Every multiple-marriage household
is added as a separate stratum. Neo4j is only read.

    python experiments/validate_classifier.py --seed 1 --roots 250 --tag dev
"""
import argparse
import hashlib
import json
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from graph_store import Graph                                    # noqa: E402
from oracle import Oracle, VOCABS, TREE_MEMBERS, judge          # noqa: E402
import appclient                                                 # noqa: E402

webapp = appclient.prepare()

_local = threading.local()


def client():
    if not hasattr(_local, "c"):
        _local.c = appclient.client("registrar")
    return _local.c


def pair_label(a_nid, b_nid):
    data = client().get(f"/api/relationship/{a_nid}/{b_nid}").get_json()
    if not data or "error" in data:
        raise RuntimeError(f"{a_nid}->{b_nid}: {data}")
    if not data.get("found"):
        return "Related", None
    return data["relationship"], data["path_length"]


def tree_nodes(nid):
    data = client().get(f"/api/family-tree/{nid}").get_json()
    if not data or "error" in data:
        raise RuntimeError(f"tree {nid}: {data}")
    return {k: v.get("_role") for k, v in data["nodes"].items()}


def sample_roots(g, rng, per_generation):
    want = {1: per_generation, 2: per_generation, 3: per_generation, 4: per_generation}
    roots = []
    seen = set()
    while any(want.values()):
        for i in rng.integers(0, g.n, 4096).tolist():
            gen = g.generation(i)
            if want[gen] and i not in seen:
                want[gen] -= 1
                seen.add(i)
                roots.append((i, f"gen{gen}"))
    return roots


def polygyny_roots(g, rng):
    """Husband, every wife and three children from each multiple-marriage household."""
    n_sp = np.diff(g.sp_ptr)
    roots = []
    for h in np.nonzero(n_sp > 1)[0].tolist():
        roots.append((h, "multi"))
        roots += [(w, "multi") for w in g.spouses(h)]
        kids = g.children(h)
        pick = rng.choice(len(kids), size=min(3, len(kids)), replace=False).tolist() if kids else []
        roots += [(kids[k], "multi") for k in pick]
    return roots


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--roots", type=int, default=250, help="roots per generation")
    ap.add_argument("--cap", type=int, default=10, help="targets per class per root")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--tag", default="run")
    ap.add_argument("--vocab", choices=sorted(VOCABS), default="v3",
                    help="which set of relations the code under test claims to name")
    args = ap.parse_args()
    VOCAB_PAIR, VOCAB_TREE = VOCABS[args.vocab]["pair"], VOCABS[args.vocab]["tree"]

    t0 = time.time()
    g = Graph()
    oracle = Oracle(g)
    rng = np.random.default_rng(args.seed)
    roots = sample_roots(g, rng, args.roots) + polygyny_roots(g, rng)
    print(f"{len(roots)} roots", file=sys.stderr)

    # ---- the oracle picks the pairs ----
    pairs = []            # (root, target, stratum)
    expected_tree = {}    # root -> {target: relations}
    for r, stratum in roots:
        rels_of = {t: oracle.relations(r, t) for t in oracle.candidates(r)}
        expected_tree[r] = rels_of
        by_class = defaultdict(list)
        for t, rels in rels_of.items():
            by_class[Oracle.primary(rels, VOCAB_PAIR)].append(t)
        for cls, members in sorted(by_class.items()):
            members.sort()
            if len(members) > args.cap:
                members = [members[k] for k in rng.choice(len(members), args.cap, replace=False)]
            pairs += [(r, t, stratum) for t in members]
    print(f"{len(pairs)} pairs x 2 directions, picked in {time.time() - t0:.0f}s", file=sys.stderr)

    # ---- pair endpoint, both directions ----
    def run_pair(job):
        a, b, stratum = job
        label, hops = pair_label(g.nid_of(a), g.nid_of(b))
        rels = oracle.relations(a, b)
        return a, b, stratum, label, hops, rels

    jobs = [(r, t, s) for r, t, s in pairs] + [(t, r, s) for r, t, s in pairs]
    t1 = time.time()
    with ThreadPoolExecutor(args.threads) as pool:
        results = list(pool.map(run_pair, jobs, chunksize=64))
    pair_seconds = time.time() - t1

    pair_stats = defaultdict(Counter)                 # stratum -> (class, verdict) counts
    wrong = Counter()
    examples = defaultdict(list)
    hop_mismatch = 0
    for a, b, stratum, label, hops, rels in results:
        cls = Oracle.primary(rels, VOCAB_PAIR)
        verdict = judge(rels, g.is_male(b), label, VOCAB_PAIR)
        for s in (stratum, "all"):
            pair_stats[s][(cls, verdict)] += 1
        if hops is not None and hops != g.distance(a, b):
            hop_mismatch += 1
        if verdict in ("wrong", "missed"):
            key = f"{cls} -> {label if verdict == 'wrong' else '(no name)'}"
            wrong[key] += 1
            if len(examples[key]) < 5:
                examples[key].append([g.nid_of(a), g.nid_of(b), label, sorted(rels)])

    # ---- family tree ----
    def run_tree(job):
        r, stratum = job
        return r, stratum, tree_nodes(g.nid_of(r))

    t2 = time.time()
    with ThreadPoolExecutor(args.threads) as pool:
        trees = list(pool.map(run_tree, roots, chunksize=8))
    tree_seconds = time.time() - t2

    tree_stats = defaultdict(Counter)
    tree_wrong = Counter()
    tree_examples = defaultdict(list)
    membership = Counter()
    missing_by_class = Counter()
    extra_by_class = Counter()
    for r, stratum, nodes in trees:
        rels_of = expected_tree[r]
        returned = set()
        for nid, role in nodes.items():
            t = g.idx(nid)
            if t == r:
                continue
            returned.add(t)
            rels = rels_of.get(t)
            if rels is None:
                rels = oracle.relations(r, t)
            cls = Oracle.primary(rels, VOCAB_TREE)
            verdict = judge(rels, g.is_male(t), role, VOCAB_TREE)
            for s in (stratum, "all"):
                tree_stats[s][(cls, verdict)] += 1
            if verdict in ("wrong", "missed"):
                key = f"{cls} -> {role if verdict == 'wrong' else '(no name)'}"
                tree_wrong[key] += 1
                if len(tree_examples[key]) < 5:
                    tree_examples[key].append([g.nid_of(r), nid, role, sorted(rels)])
            if not (rels & TREE_MEMBERS):
                membership["extra"] += 1
                extra_by_class[cls] += 1
        expected = {t for t, rels in rels_of.items() if rels & TREE_MEMBERS}
        membership["expected"] += len(expected)
        membership["returned_expected"] += len(expected & returned)
        for t in expected - returned:
            missing_by_class[Oracle.primary(rels_of[t], VOCAB_TREE)] += 1

    def table(stats):
        classes = sorted({c for c, _ in stats})
        rows = {}
        for c in classes:
            row = {v: stats[(c, v)] for v in ("correct", "wrong", "missed", "no_name")}
            row["n"] = sum(row.values())
            rows[c] = row
        return rows

    def summary(rows, vocab):
        named = {c: r for c, r in rows.items() if c in vocab}
        n = sum(r["n"] for r in named.values())
        ok = sum(r["correct"] for r in named.values())
        per_class = [r["correct"] / r["n"] for r in named.values() if r["n"]]
        other = {c: r for c, r in rows.items() if c not in vocab}
        return {
            "named_pairs": n,
            "named_correct": ok,
            "micro_accuracy": ok / n if n else None,
            "macro_accuracy": sum(per_class) / len(per_class) if per_class else None,
            "classes": len(per_class),
            "unnamed_pairs": sum(r["n"] for r in other.values()),
            "unnamed_correctly_left_unnamed": sum(r["no_name"] for r in other.values()),
            "unnamed_given_a_wrong_name": sum(r["wrong"] for r in other.values()),
        }

    app_file = HERE.parent / "app.py"
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=HERE.parent,
                                capture_output=True, text=True).stdout.strip()
    except OSError:
        commit = None

    out = {
        "config": vars(args),
        "app_py_sha256": hashlib.sha256(app_file.read_bytes()).hexdigest()[:16],
        "git_commit": commit,
        "roots": dict(Counter(s for _, s in roots)),
        "pair_endpoint": {
            "calls": len(results),
            "seconds": round(pair_seconds, 1),
            "path_length_mismatch_vs_csv_bfs": hop_mismatch,
            "summary": {s: summary(table(st), VOCAB_PAIR) for s, st in pair_stats.items()},
            "by_class": {s: table(st) for s, st in pair_stats.items()},
            "errors": dict(wrong.most_common()),
            "examples": examples,
        },
        "family_tree": {
            "trees": len(trees),
            "seconds": round(tree_seconds, 1),
            "summary": {s: summary(table(st), VOCAB_TREE) for s, st in tree_stats.items()},
            "by_class": {s: table(st) for s, st in tree_stats.items()},
            "errors": dict(tree_wrong.most_common()),
            "examples": tree_examples,
            "membership": dict(membership),
            "missing_by_class": dict(missing_by_class.most_common()),
            "extra_by_class": dict(extra_by_class.most_common()),
        },
        "total_seconds": round(time.time() - t0, 1),
    }
    dest = HERE / "results" / f"classifier_{args.tag}_seed{args.seed}.json"
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")

    for name, block in (("PAIR ENDPOINT", out["pair_endpoint"]), ("FAMILY TREE", out["family_tree"])):
        print(f"\n== {name} ==")
        print(json.dumps(block["summary"]["all"], indent=1))
        print(f"{'class':34}{'n':>7}{'ok':>7}{'wrong':>7}{'missed':>7}{'noname':>7}")
        for c, r in block["by_class"]["all"].items():
            print(f"{c:34}{r['n']:>7}{r['correct']:>7}{r['wrong']:>7}{r['missed']:>7}{r['no_name']:>7}")
        print("errors:", json.dumps(dict(list(block["errors"].items())[:25]), indent=1))
    print("\ntree membership:", out["family_tree"]["membership"])
    print("missing:", out["family_tree"]["missing_by_class"])
    print("extra:", out["family_tree"]["extra_by_class"])
    print(f"\nwrote {dest}  ({out['total_seconds']}s)")


if __name__ == "__main__":
    main()
