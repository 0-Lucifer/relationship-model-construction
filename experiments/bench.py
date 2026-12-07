"""
Time the same operations on Neo4j and PostgreSQL.

Both engines hold the same 5,130,495 people and run in Docker with the same
memory cap, one at a time. One Python client drives both. Each operation
mirrors the database work of an endpoint in app.py; the Cypher is the Cypher
the application runs and the SQL is its relational twin (bench_engines.py).

Before any timing is trusted, the two engines must return the same answer for
every input (same people, same path length). Timing covers the full round
trip seen by the client, including reading the whole result.

    python experiments/bench.py make-params            # once; needs the CSV only
    python experiments/containers.py up neo4j
    python experiments/bench.py run --engine neo4j --tag a
    python experiments/containers.py down neo4j
    python experiments/containers.py up pg
    python experiments/bench.py run --engine pg --tag a
    python experiments/bench.py check                   # compares the answers
"""
import argparse
import csv
import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

RESULTS = HERE / "results"
PARAMS = RESULTS / "bench_params.json"
HOPS_BFS = (1, 2, 3, 4, 5, 6, 8, 10, 12, 14)
HOPS_RANDOM = (16, 18, 20)
PAIRS_PER_HOP = 60


# ---------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------
def make_params(seed):
    from graph_store import Graph, CSV_PATH
    g = Graph()
    rng = np.random.default_rng(seed)

    def pick(n, ok):
        out, seen = [], set()
        while len(out) < n:
            for i in rng.integers(0, g.n, 4 * n).tolist():
                if i not in seen and ok(i):
                    seen.add(i)
                    out.append(i)
                    if len(out) == n:
                        break
        return out

    people = []
    for gen in (1, 2, 3, 4):
        people += pick(75, lambda i, gen=gen: g.generation(i) == gen)
    parents = pick(300, lambda i: len(g.children(i)) > 0)
    kids = pick(300, lambda i: g.father_of(i) is not None and g.mother_of(i) is not None)
    couples = [(g.nid_of(g.father_of(k)), g.nid_of(g.mother_of(k))) for k in kids]
    lengths = rng.choice([4, 6, 8, 10], 300).tolist()
    prefixes = [g.nid_of(i)[:k] for i, k in zip(pick(300, lambda i: True), lengths)]

    # first names that certainly occur, and strings that certainly do not
    tokens = set()
    with open(CSV_PATH, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        next(reader)
        for n, row in enumerate(reader):
            tokens.add(row[2].split()[0].lower())
            if n > 50000:
                break
    tokens = sorted(tokens)
    names_hit = [tokens[i] for i in rng.choice(len(tokens), 40, replace=False).tolist()]
    names_miss = ["".join(rng.choice(list("qxzjv"), 8).tolist()) for _ in range(40)]

    # pairs at an exact hop distance
    paths = {}
    for d in HOPS_BFS:
        pairs = []
        while len(pairs) < PAIRS_PER_HOP:
            r = int(rng.integers(0, g.n))
            ring = [n for n, dist in g.bfs(r, d).items() if dist == d]
            if ring:
                pairs.append([g.nid_of(r), g.nid_of(ring[int(rng.integers(0, len(ring)))])])
        paths[str(d)] = pairs
    far = {d: [] for d in HOPS_RANDOM}
    beyond = []
    tried = 0
    while tried < 30000 and (len(beyond) < PAIRS_PER_HOP
                             or min(len(v) for v in far.values()) < PAIRS_PER_HOP):
        a, b = rng.integers(0, g.n, 2).tolist()
        tried += 1
        d = g.distance(a, b, cap=20)
        pair = [g.nid_of(a), g.nid_of(b)]
        if d is None:
            if len(beyond) < PAIRS_PER_HOP:
                beyond.append(pair)
        elif d in far and len(far[d]) < PAIRS_PER_HOP:
            far[d].append(pair)
    for d in HOPS_RANDOM:
        paths[str(d)] = far[d]
    paths["none"] = beyond

    out = {
        "seed": seed,
        "profile": [[g.nid_of(i)] for i in people],
        "nid_prefix": [[p] for p in prefixes],
        "name_hit": [[n] for n in names_hit],
        "name_miss": [[n] for n in names_miss],
        "inheritors": [[g.nid_of(i)] for i in parents],
        "birth_audit": [list(c) for c in couples],
        "family_tree": [[g.nid_of(i)] for i in people],
        "path": paths,
        "random_pairs_tried_for_far_paths": tried,
    }
    PARAMS.write_text(json.dumps(out), encoding="utf-8")
    for k, v in out.items():
        if isinstance(v, list):
            print(f"{k:14} {len(v)} inputs")
        elif isinstance(v, dict):
            print(f"{k:14} " + ", ".join(f"{h} hops: {len(p)}" for h, p in v.items()))
        else:
            print(f"{k:14} {v}")


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------
def stats(values):
    v = sorted(values)
    if not v:
        return None
    return {"n": len(v), "median_ms": round(statistics.median(v), 3),
            "p95_ms": round(v[min(len(v) - 1, int(0.95 * len(v)))], 3),
            "mean_ms": round(statistics.fmean(v), 3),
            "min_ms": round(v[0], 3), "max_ms": round(v[-1], 3)}


def measure(engine, fn, params, reps):
    """Warm every input once, then time `reps` passes; one median per input."""
    answers = [fn(*p) for p in params]
    times = [[] for _ in params]
    server = [[] for _ in params]
    for _ in range(reps):
        for i, p in enumerate(params):
            engine.server_ms = 0.0
            t = time.perf_counter()
            fn(*p)
            times[i].append((time.perf_counter() - t) * 1000)
            server[i].append(engine.server_ms)
    return answers, [statistics.median(t) for t in times], [statistics.median(s) for s in server]


def client_info(engine_name):
    """The client program is part of every timing, so its versions are recorded."""
    import platform
    from importlib import metadata
    info = {"python": platform.python_version()}
    for pkg in (("neo4j", "neo4j-rust-ext") if engine_name == "neo4j" else ("asyncpg",)):
        try:
            info[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            info[pkg] = None
    return info


def run(engine_name, tag, reps, skip_names=False):
    from bench_engines import Neo, Postgres, CTE_TIMEOUT_S
    params = json.loads(PARAMS.read_text(encoding="utf-8"))
    engine = Neo() if engine_name == "neo4j" else Postgres()
    out = {"engine": engine_name, "version": engine.version(), "reps": reps,
           "client": client_info(engine_name),
           "started": time.strftime("%Y-%m-%d %H:%M:%S"), "ops": {}, "answers": {},
           "per_input_ms": {}}

    def do(label, fn, plist):
        t = time.time()
        answers, client, server = measure(engine, fn, plist, reps)
        out["ops"][label] = {"client": stats(client)}
        if engine_name == "neo4j":
            out["ops"][label]["server_reported"] = stats(server)
        out["answers"][label] = answers
        out["per_input_ms"][label] = [round(v, 4) for v in client]   # for paired tests
        print(f"{label:16} {out['ops'][label]['client']}  ({time.time() - t:.0f}s)", flush=True)

    for op in ("profile", "nid_prefix", "name_hit", "name_miss", "inheritors",
               "birth_audit", "family_tree"):
        if skip_names and op.startswith("name_"):      # the two full scans take most of a pass
            continue
        do(op, getattr(engine, op), params[op])
    for hop, pairs in params["path"].items():
        do(f"path_{hop}", engine.path, pairs)
    if engine_name == "pg":            # the first version of the SQL search, for comparison
        for hop, pairs in params["path"].items():
            do(f"path_temp_{hop}", engine.path_temp, pairs)

    # The two searches stop at twenty rows, and the engines may pick different
    # twenty. Their full match counts are compared instead (not timed).
    out["answers"]["count_nid_prefix"] = [engine.count_prefix(*p) for p in params["nid_prefix"]]
    if not skip_names:
        out["answers"]["count_name"] = [engine.count_name(*p)
                                        for p in params["name_hit"] + params["name_miss"]]
    out["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")

    engine.close()
    dest = RESULTS / f"bench_{engine_name}_{tag}.json"
    dest.write_text(json.dumps(out), encoding="utf-8")
    print("wrote", dest)


def run_cte(tag, pairs_per_hop=12):
    """
    The textbook recursive query on PostgreSQL, added to an existing result
    file. It grows every path level by level, so its cost rises steeply with
    distance. Each hop count gets a few pairs. A pair that answers within two
    seconds is timed three times and its median is kept; a slower pair is timed
    once. The pass stops once most pairs of a hop count time out.
    """
    from bench_engines import Postgres, CTE_TIMEOUT_S
    params = json.loads(PARAMS.read_text(encoding="utf-8"))
    dest = RESULTS / f"bench_pg_{tag}.json"
    out = json.loads(dest.read_text(encoding="utf-8"))
    engine = Postgres()
    engine.path_cte(*params["path"]["2"][0])           # warm-up
    for hop, pairs in params["path"].items():
        if hop == "none":
            continue
        answers, times = [], []
        for a, b in pairs[:pairs_per_hop]:
            t = time.perf_counter()
            answers.append(engine.path_cte(a, b))
            took = [(time.perf_counter() - t) * 1000]
            if answers[-1] != "timeout" and took[0] < 2000:
                for _ in range(2):
                    t = time.perf_counter()
                    engine.path_cte(a, b)
                    took.append((time.perf_counter() - t) * 1000)
            times.append(statistics.median(took))
        done = [t for t, a in zip(times, answers) if a != "timeout"]
        label = f"path_cte_{hop}"
        out["ops"][label] = {"client": stats(done) if done else None,
                             "timeouts": answers.count("timeout"),
                             "tried": len(answers), "timeout_s": CTE_TIMEOUT_S}
        out["answers"][label] = answers
        dest.write_text(json.dumps(out), encoding="utf-8")
        print(f"{label:16} {out['ops'][label]}", flush=True)
        if answers.count("timeout") > len(answers) // 2:
            break
    engine.close()


def floor(engine_name, tag="", n=1000):
    """
    The cost of one round trip that does no work (RETURN 1 / SELECT 1). The two
    client drivers are different programs, so this is the part of every timing
    that belongs to the driver and the wire, not to the database.
    """
    from bench_engines import Neo, Postgres
    engine = Neo() if engine_name == "neo4j" else Postgres()
    empty = "RETURN 1 AS x" if engine_name == "neo4j" else "SELECT 1 AS x"
    for _ in range(200):
        engine.q(empty)
    times = []
    for _ in range(n):
        t = time.perf_counter()
        engine.q(empty)
        times.append((time.perf_counter() - t) * 1000)
    engine.close()
    out = {"engine": engine_name, "query": empty, "client": stats(times),
           "client_program": client_info(engine_name), "when": time.strftime("%Y-%m-%d %H:%M:%S")}
    name = f"bench_floor_{engine_name}{'_' + tag if tag else ''}.json"
    (RESULTS / name).write_text(json.dumps(out), encoding="utf-8")
    print(out)


def check(neo_tag, pg_tag):
    """Both engines must have returned the same answers."""
    a = json.loads((RESULTS / f"bench_neo4j_{neo_tag}.json").read_text(encoding="utf-8"))["answers"]
    b = json.loads((RESULTS / f"bench_pg_{pg_tag}.json").read_text(encoding="utf-8"))["answers"]
    print(f"comparing bench_neo4j_{neo_tag}.json with bench_pg_{pg_tag}.json")
    ok = True
    for label in a:
        if label not in b:
            print(f"{label:16} not in the PostgreSQL file, skipped")
            continue
        same = a[label] == b.get(label)
        ok &= same
        where = ""
        if not same and b.get(label):
            first = next((i for i, (x, y) in enumerate(zip(a[label], b[label])) if x != y), "?")
            where = f"  first difference at input {first}"
        print(f"{label:16} {'same' if same else 'DIFFERENT'} ({len(a[label])} inputs){where}")
    for label in b:
        if label.startswith("path_cte_"):
            want = a["path_" + label.split("_")[-1]]
            good = all(g == "timeout" or g == w for g, w in zip(b[label], want))
            ok &= good
            print(f"{label:16} {'same where it finished' if good else 'DIFFERENT'}")
        elif label.startswith("path_temp_"):
            good = b[label] == a["path_" + label.split("_")[-1]]
            ok &= good
            print(f"{label:16} {'same' if good else 'DIFFERENT'} ({len(b[label])} inputs)")
    # the hop count of every path pair is known from the breadth-first search on the CSV
    for label, got in a.items():
        if label.startswith("path_"):
            hop = label.split("_")[-1]
            want = None if hop == "none" else int(hop)
            good = all(g == want for g in got)
            ok &= good
            if not good:
                print(f"{label:16} DIFFERENT from the true hop count")
    print("ALL ANSWERS AGREE" if ok else "ANSWERS DISAGREE")
    return ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    mp = sub.add_parser("make-params")
    mp.add_argument("--seed", type=int, default=11)
    rp = sub.add_parser("run")
    rp.add_argument("--engine", choices=("neo4j", "pg"), required=True)
    rp.add_argument("--tag", default="a")
    rp.add_argument("--reps", type=int, default=5)
    rp.add_argument("--skip-names", action="store_true",
                    help="leave out the two name searches (for a repeat pass)")
    fp = sub.add_parser("floor")
    fp.add_argument("--engine", choices=("neo4j", "pg"), required=True)
    fp.add_argument("--tag", default="")
    cp = sub.add_parser("cte")
    cp.add_argument("--tag", default="a")
    kp = sub.add_parser("check")
    kp.add_argument("--neo-tag", default="c")
    kp.add_argument("--pg-tag", default="c")
    args = ap.parse_args()
    if args.cmd == "make-params":
        make_params(args.seed)
    elif args.cmd == "run":
        run(args.engine, args.tag, args.reps, args.skip_names)
    elif args.cmd == "floor":
        floor(args.engine, args.tag)
    elif args.cmd == "cte":
        run_cte(args.tag)
    else:
        sys.exit(0 if check(args.neo_tag, args.pg_tag) else 1)
