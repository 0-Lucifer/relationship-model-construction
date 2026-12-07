"""
Print the benchmark results side by side, from the result files only.

    python experiments/bench_report.py --neo-tag c --pg-tag c

Shows, for every operation: the end-to-end median and 95th percentile for both
engines, the empty-query floor, the time inside the engine for one input, the
recursive query and the first version of the SQL search for the path rows, the
second pass where there is one, and the throughput under concurrent clients.
"""
import argparse
import json
from pathlib import Path

R = Path(__file__).resolve().parent / "results"
LOCAL = ("profile", "nid_prefix", "inheritors", "birth_audit", "family_tree", "name_hit", "name_miss")
HOPS = ("1", "2", "3", "4", "5", "6", "8", "10", "12", "14", "16", "18", "20", "none")


def load(name):
    p = R / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def med(d, op, key="median_ms"):
    try:
        c = d["ops"][op]["client"]
        return c[key] if c else None
    except (KeyError, TypeError):
        return None


def f(v, nd=2):
    return "-" if v is None else f"{v:,.{nd}f}"


def main(neo_tag, pg_tag, neo2, pg2):
    neo, pg = load(f"bench_neo4j_{neo_tag}.json"), load(f"bench_pg_{pg_tag}.json")
    n2 = load(f"bench_neo4j_{neo2}.json") if neo2 else None
    p2 = load(f"bench_pg_{pg2}.json") if pg2 else None
    sn, sp = load(f"bench_server_neo4j_{neo_tag}.json") or load("bench_server_neo4j_c.json"), load("bench_server_pg_c.json")
    for name, d in (("neo4j", neo), ("pg", pg)):
        if d:
            print(f"{name}: {d['version']} client {d.get('client')} reps {d['reps']} started {d['started']}")
    for name in sorted(R.glob("bench_floor_*.json")):
        d = json.loads(name.read_text(encoding="utf-8"))
        print(f"floor {name.name}: median {d['client']['median_ms']} ms p95 {d['client']['p95_ms']} {d.get('client_program')}")
    print()
    print(f"{'operation':13} {'neo med':>9} {'neo p95':>9} {'pg med':>9} {'pg p95':>9} {'pg/neo':>7} "
          f"{'neo eng us':>11} {'pg eng us':>10} {'cte med':>9} {'old pg':>8} {'neo #2':>8} {'pg #2':>8}")
    ops = list(LOCAL) + [f"path_{h}" for h in HOPS]
    for op in ops:
        a, b = med(neo, op), med(pg, op)
        ratio = (b / a) if a and b else None
        eng_key = {"family_tree": None}.get(op, op)
        en = sn["ops"].get(op, {}).get("per_input_us") if sn else None
        ep = sp["ops"].get(op, {}).get("per_input_us") if sp else None
        hop = op.split("_")[-1]
        cte = med(pg, f"path_cte_{hop}") if op.startswith("path_") else None
        if op.startswith("path_") and pg and f"path_cte_{hop}" in pg["ops"] and cte is None:
            cte = float("inf")
        old = med(pg, f"path_temp_{hop}") if op.startswith("path_") else None
        print(f"{op:13} {f(a):>9} {f(med(neo, op, 'p95_ms')):>9} {f(b):>9} {f(med(pg, op, 'p95_ms')):>9} "
              f"{f(ratio):>7} {f(en, 1):>11} {f(ep, 1):>10} {f(cte):>9} {f(old):>8} "
              f"{f(med(n2, op)):>8} {f(med(p2, op)):>8}")
    for label in ("ancestors", "descendants"):
        en = sn["ops"].get(label, {}).get("per_input_us") if sn else None
        ep = sp["ops"].get(label, {}).get("per_input_us") if sp else None
        print(f"{label:13} {'':>9} {'':>9} {'':>9} {'':>9} {'':>7} {f(en, 1):>11} {f(ep, 1):>10}")
    if neo and "server_reported" in neo["ops"].get("profile", {}):
        print("\nNeo4j's own counters (whole milliseconds), median per operation:",
              {op: neo["ops"][op]["server_reported"]["median_ms"] for op in LOCAL if op in neo["ops"]})
    print()
    for eng, tag in (("neo4j", neo_tag), ("pg", pg_tag)):
        c = load(f"bench_concurrent_{eng}_{tag}.json") or load(f"bench_concurrent_{eng}_c.json")
        if not c:
            continue
        for op, d in c["ops"].items():
            print(f"concurrent {eng:5} {op:12} " + "  ".join(
                f"{n} cl: {r['per_second']:>8} /s med {r['median_ms']:>7} p95 {r['p95_ms']:>7}"
                for n, r in d["clients"].items()))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--neo-tag", default="c")
    ap.add_argument("--pg-tag", default="c")
    ap.add_argument("--neo2", default="")
    ap.add_argument("--pg2", default="")
    a = ap.parse_args()
    main(a.neo_tag, a.pg_tag, a.neo2, a.pg2)
