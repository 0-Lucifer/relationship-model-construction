"""
Paired comparison of the two engines on the same inputs.

Both result files hold one median time per input, in the same input order,
so every input gives a pair (Neo4j time, PostgreSQL time). For each operation
this script reports the share of inputs on which each engine was faster, the
median of the per-input ratio with a bootstrap 95% interval, and a two-sided
Wilcoxon signed-rank test (normal approximation with tie correction).

    python experiments/bench_stats.py --neo-tag c --pg-tag c
"""
import argparse
import json
import math
from pathlib import Path

import numpy as np

R = Path(__file__).resolve().parent / "results"


def wilcoxon(d):
    """Two-sided Wilcoxon signed-rank test on the differences d; returns (z, p)."""
    d = d[d != 0]
    n = len(d)
    if n < 10:
        return None, None
    order = np.argsort(np.abs(d))
    ranks = np.empty(n)
    a = np.abs(d)[order]
    i = 0
    tie_term = 0.0
    while i < n:                                   # average ranks over ties
        j = i
        while j + 1 < n and a[j + 1] == a[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2 + 1
        t = j - i + 1
        tie_term += t ** 3 - t
        i = j + 1
    w_plus = ranks[d > 0].sum()
    mean = n * (n + 1) / 4
    var = n * (n + 1) * (2 * n + 1) / 24 - tie_term / 48
    z = (w_plus - mean) / math.sqrt(var)
    p = math.erfc(abs(z) / math.sqrt(2))
    return round(float(z), 2), p


def main(neo_tag, pg_tag, boot=5000, seed=3):
    neo = json.loads((R / f"bench_neo4j_{neo_tag}.json").read_text(encoding="utf-8"))
    pg = json.loads((R / f"bench_pg_{pg_tag}.json").read_text(encoding="utf-8"))
    rng = np.random.default_rng(seed)
    tag = neo_tag if neo_tag == pg_tag else f"{neo_tag}_vs_{pg_tag}"
    out = {"neo4j_file": f"bench_neo4j_{neo_tag}.json", "pg_file": f"bench_pg_{pg_tag}.json",
           "neo4j_client": neo.get("client"), "pg_client": pg.get("client"),
           "bootstrap_resamples": boot, "ops": {}}
    print(f"{'operation':14} {'n':>4} {'neo med':>8} {'pg med':>8} {'pg faster':>10} "
          f"{'neo/pg':>7} {'95% interval':>16} {'z':>7} {'p':>9}")
    for op in neo["per_input_ms"]:
        a = np.array(neo["per_input_ms"][op])
        b = np.array(pg["per_input_ms"][op])
        assert len(a) == len(b), op
        ratio = a / b                              # above 1: PostgreSQL faster
        med = float(np.median(ratio))
        idx = rng.integers(0, len(a), size=(boot, len(a)))
        boots = np.median(ratio[idx], axis=1)
        lo, hi = (float(x) for x in np.percentile(boots, [2.5, 97.5]))
        z, p = wilcoxon(a - b)
        row = {"n": len(a), "neo4j_median_ms": round(float(np.median(a)), 3),
               "pg_median_ms": round(float(np.median(b)), 3),
               "pg_faster_share": round(float((b < a).mean()), 4),
               "neo4j_faster_share": round(float((a < b).mean()), 4),
               "median_ratio_neo_over_pg": round(med, 3),
               "ratio_ci95": [round(lo, 3), round(hi, 3)], "wilcoxon_z": z, "wilcoxon_p": p}
        out["ops"][op] = row
        ptxt = "n/a" if p is None else ("<1e-15" if p < 1e-15 else f"{p:.1e}")
        print(f"{op:14} {row['n']:>4} {row['neo4j_median_ms']:>8} {row['pg_median_ms']:>8} "
              f"{row['pg_faster_share']:>10.1%} {med:>7.2f} [{lo:6.2f},{hi:6.2f}] {str(z):>7} {ptxt:>9}")
    (R / f"bench_paired_{tag}.json").write_text(json.dumps(out), encoding="utf-8")
    print("wrote", R / f"bench_paired_{tag}.json")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--neo-tag", default="c")
    ap.add_argument("--pg-tag", default="c")
    a = ap.parse_args()
    main(a.neo_tag, a.pg_tag)
