"""
Run the real birth-registration audit on the planted test households.

The households go into the Docker copy of the graph only (never the working
database), under a reserved NID prefix, and are removed again at the end. The
audit is the application's own endpoint, /api/birth-audit, called through
Flask's test client with the application pointed at the Docker copy.

What the audit flagged is written to disk before the answer key is opened.

    python experiments/plant_anomalies.py --seed 7
    python experiments/eval_audit.py
"""
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from neo4j import GraphDatabase

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from containers import NEO, env                    # noqa: E402
from graph_store import DATA_DIR                   # noqa: E402
from neo4j_replica import EXPECTED, counts         # noqa: E402

RESULTS = HERE / "results"


def load(driver, records):
    with driver.session(database="neo4j") as s:
        for i in range(0, len(records), 2000):
            batch = records[i:i + 2000]
            s.run("""
                UNWIND $batch AS row
                CREATE (c:Citizen {nid: row.nid})
                SET c.brn = row.brn, c.full_name = row.full_name, c.gender = row.gender,
                    c.blood_group = row.blood_group, c.dob = row.dob, c.religion = row.religion,
                    c.perm_address = row.perm_address, c.pres_address = row.pres_address
            """, batch=batch).consume()
        for i in range(0, len(records), 2000):
            batch = records[i:i + 2000]
            s.run("""
                UNWIND $batch AS row
                WITH row WHERE row.father_nid IS NOT NULL
                MATCH (c:Citizen {nid: row.nid}), (f:Citizen {nid: row.father_nid})
                CREATE (c)-[:HAS_FATHER]->(f)
            """, batch=batch).consume()
            s.run("""
                UNWIND $batch AS row
                WITH row WHERE row.mother_nid IS NOT NULL
                MATCH (c:Citizen {nid: row.nid}), (m:Citizen {nid: row.mother_nid})
                CREATE (c)-[:HAS_MOTHER]->(m)
            """, batch=batch).consume()


def remove(driver, prefix):
    with driver.session(database="neo4j") as s:
        s.run("MATCH (c:Citizen) WHERE c.nid STARTS WITH $p DETACH DELETE c", p=prefix).consume()


def detect(couples):
    """Call the application's audit endpoint for every couple."""
    import appclient
    webapp = appclient.prepare()
    uri = f"bolt://127.0.0.1:{NEO['bolt']}"
    webapp.driver = GraphDatabase.driver(uri, auth=("neo4j", env()["BENCH_NEO4J_PASSWORD"]))
    webapp.NEO4J_DB = "neo4j"
    client = appclient.client("auditor")             # the role the audit is meant for
    out = []
    for father, mother in couples:
        r = client.get(f"/api/birth-audit/{father}/{mother}")
        assert r.status_code == 200, (r.status_code, r.get_data(as_text=True)[:200])
        body = r.get_json()
        out.append({
            "father": father, "mother": mother,
            "children": [c["nid"] for c in body["children"]],
            "pairs": [[f["child_a_nid"], f["child_b_nid"], f["gap_days"], f["status"]]
                      for f in body["flags"]],
        })
    webapp.driver.close()
    return out, webapp.MIN_BIRTH_GAP_DAYS


def score(detections, key):
    by_couple = {(d["father"], d["mother"]): d for d in detections}
    kinds = defaultdict(Counter)
    for h in key["households"]:
        d = by_couple[(h["father"], h["mother"])]
        flagged = [p for p in d["pairs"] if p[3] == "flagged"]
        k = kinds[h["kind"]]
        k["households"] += 1
        k["flagged"] += bool(flagged)
        k["negative_gap"] += any(p[2] < 0 for p in flagged)
        for nid in h["planted"]:
            k["planted"] += 1
            mine = [p for p in d["pairs"] if nid in p[:2]]
            if any(p[3] == "flagged" for p in mine):
                k["caught"] += 1
            elif any(p[3] == "twins" for p in mine):
                k["seen_as_twins"] += 1
            elif nid not in d["children"]:
                k["not_listed"] += 1
            else:
                k["passed_as_normal"] += 1
    table = {name: dict(c) for name, c in kinds.items()}

    ok = [c for name, c in kinds.items() if name.startswith("ok_")]
    bad = [c for name, c in kinds.items() if not name.startswith("ok_")]
    tp_h = sum(c["flagged"] for c in bad)
    fp_h = sum(c["flagged"] for c in ok)
    n_bad, n_ok = sum(c["households"] for c in bad), sum(c["households"] for c in ok)
    planted, caught = sum(c["planted"] for c in bad), sum(c["caught"] for c in bad)
    recall, fpr = caught / planted, fp_h / n_ok
    summary = {
        "households": n_bad + n_ok, "with_error": n_bad, "without_error": n_ok,
        "planted_records": planted, "caught": caught, "recall": round(recall, 4),
        "false_alarm_households": fp_h, "false_alarm_rate": round(fpr, 4),
        "flagged_households_with_error": tp_h,
        "precision_at_test_mix": round(tp_h / (tp_h + fp_h), 4),
        # the test mix holds far more errors than a real registry would;
        # precision at lower shares follows from recall and the false-alarm rate
        "precision_if_share_with_error": {
            str(p): round(p * (tp_h / n_bad) / (p * (tp_h / n_bad) + (1 - p) * fpr), 4)
            for p in (0.10, 0.01, 0.001)},
        "false_alarm_rate_ordinary_only": round(
            kinds["ok_ordinary"]["flagged"] / kinds["ok_ordinary"]["households"], 4),
    }
    return summary, table


def main():
    cases = json.loads((RESULTS / "audit_cases.json").read_text(encoding="utf-8"))
    uri = f"bolt://127.0.0.1:{NEO['bolt']}"
    assert uri.endswith(":57687"), "test households only go into the benchmark container"
    password = env()["BENCH_NEO4J_PASSWORD"]
    if counts(uri, password) != EXPECTED:
        raise SystemExit("the Docker copy is not in its clean state; not loading test data")

    driver = GraphDatabase.driver(uri, auth=("neo4j", password))
    remove(driver, cases["prefix"])
    t = time.time()
    try:
        load(driver, cases["records"])
        detections, min_gap = detect(cases["couples"])
    finally:
        remove(driver, cases["prefix"])
        driver.close()
    seconds = round(time.time() - t, 1)
    (RESULTS / "audit_detections.json").write_text(json.dumps(detections), encoding="utf-8")
    if counts(uri, password) != EXPECTED:
        raise SystemExit("clean-up failed: the Docker copy no longer matches")

    # only now is the answer key opened
    key = json.loads((DATA_DIR / "audit_key.json").read_text(encoding="utf-8"))
    assert key["seed"] == cases["seed"]
    summary, table = score(detections, key)
    out = {"seed": cases["seed"], "min_gap_days": min_gap, "seconds": seconds,
           "records_loaded": len(cases["records"]), "summary": summary, "by_kind": table}
    (RESULTS / "audit_eval.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    cols = ["households", "flagged", "planted", "caught", "seen_as_twins",
            "passed_as_normal", "not_listed", "negative_gap"]
    print(f"{'kind':22}" + "".join(f"{c[:11]:>12}" for c in cols))
    for name, _ in key["plan"]:
        print(f"{name:22}" + "".join(f"{table[name].get(c, 0):>12}" for c in cols))


if __name__ == "__main__":
    main()
