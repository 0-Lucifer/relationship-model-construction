"""
Throughput under concurrent clients, one engine at a time.

Every client is its own process with its own connection, so the interpreter
lock of one client cannot hold another back. Each client repeats one operation
on random inputs from the benchmark's input file. Requests that start and end
inside the measuring window are counted; the time before the window warms the
caches. The script reports completed requests per second and latency
percentiles for each number of clients.

    python experiments/bench_concurrent.py --engine pg --tag a
"""
import argparse
import json
import multiprocessing as mp
import random
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
RESULTS = HERE / "results"
PARAMS = RESULTS / "bench_params.json"

OPS = ("profile", "family_tree", "path_near", "path_far")
NEAR = ("1", "2", "3", "4", "5", "6")          # the range that holds every named relationship
FAR = ("14", "16", "18", "20")
START_ALLOWANCE_S = 10                         # for the processes to start and connect


def inputs(params, op):
    if op == "path_near":
        return [p for h in NEAR for p in params["path"][h]]
    if op == "path_far":
        return [p for h in FAR for p in params["path"][h]]
    return params[op]


def client(engine_name, op, plist, seed, t_start, t_end, out):
    from bench_engines import Neo, Postgres
    engine = Neo() if engine_name == "neo4j" else Postgres(create_function=False)
    fn = engine.path if op.startswith("path") else getattr(engine, op)
    rng = random.Random(seed)
    latencies, first = [], None
    while True:
        p = rng.choice(plist)
        wall = time.time()
        if wall >= t_end:
            break
        if first is None:
            first = wall
        t = time.perf_counter()
        fn(*p)
        took = time.perf_counter() - t
        if wall >= t_start and wall + took <= t_end:
            latencies.append(took * 1000)
    engine.close()
    out.put((first, latencies))


def summarise(latencies, seconds):
    v = sorted(latencies)
    pick = lambda q: round(v[min(len(v) - 1, int(q * len(v)))], 3)
    return {"requests": len(v), "per_second": round(len(v) / seconds, 1),
            "median_ms": round(statistics.median(v), 3), "p95_ms": pick(0.95), "p99_ms": pick(0.99)}


def run(engine_name, tag, levels, seconds, warm):
    from bench_engines import Neo, Postgres
    params = json.loads(PARAMS.read_text(encoding="utf-8"))
    probe = Neo() if engine_name == "neo4j" else Postgres()      # also creates the SQL path function once
    out = {"engine": engine_name, "version": probe.version(), "seconds": seconds, "warm_seconds": warm,
           "levels": levels, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "ops": {}}
    probe.close()
    dest = RESULTS / f"bench_concurrent_{engine_name}_{tag}.json"
    for op in OPS:
        plist = inputs(params, op)
        out["ops"][op] = {"inputs": len(plist), "clients": {}}
        for n in levels:
            queue = mp.Queue()
            t_start = time.time() + START_ALLOWANCE_S + warm
            t_end = t_start + seconds
            procs = [mp.Process(target=client,
                                args=(engine_name, op, plist, 1000 * n + i, t_start, t_end, queue))
                     for i in range(n)]
            for p in procs:
                p.start()
            got = [queue.get(timeout=START_ALLOWANCE_S + warm + seconds + 180) for _ in procs]
            for p in procs:
                p.join()
            late = sum(1 for first, _ in got if first is None or first > t_start)
            row = summarise([x for _, lat in got for x in lat], seconds)
            row["clients_started_late"] = late
            row["per_client_requests"] = sorted(len(lat) for _, lat in got)
            out["ops"][op]["clients"][str(n)] = row
            dest.write_text(json.dumps(out), encoding="utf-8")
            print(f"{op:12} clients={n:<3} {row['per_second']:>9} req/s  median {row['median_ms']} ms  "
                  f"p95 {row['p95_ms']} ms  late={late}", flush=True)
    print("wrote", dest)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=("neo4j", "pg"), required=True)
    ap.add_argument("--tag", default="a")
    ap.add_argument("--levels", default="1,2,4,8,16")
    ap.add_argument("--seconds", type=float, default=12)
    ap.add_argument("--warm", type=float, default=4)
    a = ap.parse_args()
    run(a.engine, a.tag, [int(x) for x in a.levels.split(",")], a.seconds, a.warm)
