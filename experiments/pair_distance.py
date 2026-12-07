"""
How far apart are two citizens picked at random?

Shortest-path length over parent and marriage links for random pairs, computed
on the arrays built from the CSV (no database). The application caps its own
search at 20 hops, so this shows how many random pairs that cap leaves out.

    python experiments/pair_distance.py --pairs 500 --seed 5
"""
import argparse
import json
import random
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from graph_store import Graph                      # noqa: E402

CAP = 60


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", type=int, default=500)
    ap.add_argument("--seed", type=int, default=5)
    args = ap.parse_args()
    g, rng, t = Graph(), random.Random(args.seed), time.time()
    found, none = [], 0
    for _ in range(args.pairs):
        a, b = rng.randrange(g.n), rng.randrange(g.n)
        d = g.distance(a, b, cap=CAP)
        if d is None:
            none += 1
        else:
            found.append(d)
    hist = Counter(found)
    out = {
        "pairs": args.pairs, "seed": args.seed, "cap": CAP,
        "connected_within_cap": len(found), "not_connected_within_cap": none,
        "median_hops": statistics.median(found), "min_hops": min(found), "max_hops": max(found),
        "within_20_hops": sum(1 for d in found if d <= 20),
        "share_within_20_hops": round(sum(1 for d in found if d <= 20) / args.pairs, 4),
        "histogram": {str(k): hist[k] for k in sorted(hist)},
        "seconds": round(time.time() - t, 1),
    }
    (HERE / "results" / "pair_distance.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "histogram"}, indent=1))
    print(out["histogram"])


if __name__ == "__main__":
    main()
