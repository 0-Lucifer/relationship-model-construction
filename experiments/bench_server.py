"""
Time the engines from the inside, without the client.

bench.py times a full round trip, so every figure it reports includes the
client driver and the wire. The two drivers are different programs, and for
the short operations they cost more than the database work. This script
removes them from the measurement.

All inputs of one operation are sent in a single statement. The server then
reads its own clock before the first input and after the last one:

  Neo4j        datetime.realtime() before the UNWIND and again after the rows
               have been collected into a list
  PostgreSQL   the Execution Time that EXPLAIN (ANALYZE, TIMING OFF, SERIALIZE)
               reports for the same statement; SERIALIZE adds the cost of
               turning the rows into their wire format

Neither figure includes planning, the network or the client. PostgreSQL's
JIT compiler is switched off for these batched statements (see run()). Dividing by the
number of inputs gives the engine's own time for one input. Both statements
are run five times untimed and then fifteen times; the median is kept.

    python experiments/bench_server.py --engine pg --tag c
"""
import argparse
import json
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
RESULTS = HERE / "results"
PARAMS = RESULTS / "bench_params.json"
WARM = 5                                           # untimed runs of each statement

from bench_engines import cols                     # noqa: E402

# ---------------------------------------------------------------------------
# Neo4j: the Cypher of bench_engines.Neo with UNWIND in front and a clock around it
# ---------------------------------------------------------------------------
NEO = {
    "profile": """
        WITH datetime.realtime() AS t0
        UNWIND $rows AS p
        MATCH (c:Citizen {nid: p[0]})
        WITH t0, collect(properties(c)) AS out
        RETURN t0, datetime.realtime() AS t1, size(out) AS n""",
    "inheritors": """
        WITH datetime.realtime() AS t0
        UNWIND $rows AS p
        MATCH (child:Citizen)-[:HAS_FATHER|HAS_MOTHER]->(parent:Citizen {nid: p[0]})
        WITH t0, p[0] AS parent, properties(child) AS child ORDER BY parent, child.dob
        WITH t0, collect(child) AS out
        RETURN t0, datetime.realtime() AS t1, size(out) AS n""",
    "birth_audit": """
        WITH datetime.realtime() AS t0
        UNWIND $rows AS p
        MATCH (child:Citizen)-[:HAS_FATHER]->(f:Citizen {nid: p[0]}),
              (child)-[:HAS_MOTHER]->(m:Citizen {nid: p[1]})
        WITH t0, p[0] AS father, properties(child) AS child ORDER BY father, child.dob
        WITH t0, collect(child) AS out
        RETURN t0, datetime.realtime() AS t1, size(out) AS n""",
    "ancestors": """
        WITH datetime.realtime() AS t0
        UNWIND $rows AS p
        MATCH path = (c:Citizen {nid: p[0]})-[:HAS_FATHER|HAS_MOTHER*1..10]->(ancestor)
        UNWIND relationships(path) AS rel
        WITH t0, p[0] AS root, startNode(rel) AS child, endNode(rel) AS parent, type(rel) AS rtype
        WITH DISTINCT t0, root, child.nid AS child_nid, parent.nid AS parent_nid,
                      properties(parent) AS parent_props, properties(child) AS child_props, rtype
        WITH t0, collect([child_nid, parent_nid, parent_props, child_props, rtype]) AS out
        RETURN t0, datetime.realtime() AS t1, size(out) AS n""",
    "descendants": """
        WITH datetime.realtime() AS t0
        UNWIND $rows AS p
        MATCH path = (desc)-[:HAS_FATHER|HAS_MOTHER*1..10]->(c:Citizen {nid: p[0]})
        UNWIND relationships(path) AS rel
        WITH t0, p[0] AS root, startNode(rel) AS child, endNode(rel) AS parent, type(rel) AS rtype
        WITH DISTINCT t0, root, child.nid AS child_nid, parent.nid AS parent_nid,
                      properties(child) AS child_props, properties(parent) AS parent_props, rtype
        WITH t0, collect([child_nid, parent_nid, child_props, parent_props, rtype]) AS out
        RETURN t0, datetime.realtime() AS t1, size(out) AS n""",
    "path": """
        WITH datetime.realtime() AS t0
        UNWIND $rows AS p
        MATCH (a:Citizen {nid: p[0]}), (b:Citizen {nid: p[1]})
        MATCH path = shortestPath((a)-[:HAS_FATHER|HAS_MOTHER|MARRIED_TO*..20]-(b))
        WITH t0, collect({n: [n IN nodes(path) | properties(n)],
                          r: [r IN relationships(path) |
                              {type: type(r), start: startNode(r).nid, end: endNode(r).nid}]}) AS out
        RETURN t0, datetime.realtime() AS t1, size(out) AS n,
               reduce(s = 0, o IN out | s + size(o.r)) AS hops""",
    # Pairs with no path within 20 hops give no row, and an aggregation over no
    # rows returns nothing. OPTIONAL MATCH keeps one row per pair; the search
    # itself is the same.
    "path_none": """
        WITH datetime.realtime() AS t0
        UNWIND $rows AS p
        MATCH (a:Citizen {nid: p[0]}), (b:Citizen {nid: p[1]})
        OPTIONAL MATCH path = shortestPath((a)-[:HAS_FATHER|HAS_MOTHER|MARRIED_TO*..20]-(b))
        WITH t0, collect(CASE WHEN path IS NULL THEN 0 ELSE length(path) END) AS out
        RETURN t0, datetime.realtime() AS t1, size(out) AS n,
               reduce(s = 0, o IN out | s + o) AS hops""",
}


def neo_engine_ms(session, cypher, rows):
    r = session.run(cypher, rows=rows).single()
    took = r["t1"].to_native() - r["t0"].to_native()
    return took.total_seconds() * 1000, r["n"], (r["hops"] if "hops" in r.keys() else None)


# ---------------------------------------------------------------------------
# PostgreSQL: the SQL of bench_engines.Postgres over unnest($n)
# ---------------------------------------------------------------------------
def lit(values, kind="text"):
    """An SQL array literal; the values are digit strings from the input file."""
    for v in values:
        assert str(v).isdigit(), v
    if kind == "bigint":
        return "ARRAY[" + ",".join(str(int(v)) for v in values) + "]::bigint[]"
    return "ARRAY[" + ",".join(f"'{v}'" for v in values) + "]::text[]"


def pg_sql(op, rows):
    a = [r[0] for r in rows]
    b = [r[1] for r in rows] if len(rows[0]) > 1 else None
    if op == "profile":
        return f"SELECT {cols('c')} FROM unnest({lit(a)}) AS u(nid) JOIN citizen c ON c.nid = u.nid"
    if op == "inheritors":
        return f"""
            SELECT k.* FROM unnest({lit(a)}) AS u(nid)
            CROSS JOIN LATERAL (
                SELECT {cols('c')} FROM citizen c WHERE c.father_nid = u.nid
                UNION ALL
                SELECT {cols('c')} FROM citizen c WHERE c.mother_nid = u.nid) k
            ORDER BY u.nid, k.dob"""
    if op == "birth_audit":
        return f"""
            SELECT {cols('c')} FROM unnest({lit(a)}, {lit(b)}) AS u(f, m)
            JOIN citizen c ON c.father_nid = u.f AND c.mother_nid = u.m
            ORDER BY u.f, c.dob"""
    # The two tree walks keep the recursive query of the application and run it once
    # per person (LATERAL). One recursive query over all people at once would get a
    # different plan, with a scan of the whole table at every level.
    if op == "ancestors":
        return f"""
            SELECT t.* FROM unnest({lit(a)}) AS u(nid)
            CROSS JOIN LATERAL (
                WITH RECURSIVE up(child_nid, parent_nid, rtype, depth) AS (
                    SELECT c.nid, v.parent, v.rtype, 1
                    FROM citizen c
                    CROSS JOIN LATERAL (VALUES (c.father_nid, 'HAS_FATHER'),
                                               (c.mother_nid, 'HAS_MOTHER')) v(parent, rtype)
                    WHERE c.nid = u.nid AND v.parent IS NOT NULL
                  UNION ALL
                    SELECT c.nid, v.parent, v.rtype, up.depth + 1
                    FROM up JOIN citizen c ON c.nid = up.parent_nid
                    CROSS JOIN LATERAL (VALUES (c.father_nid, 'HAS_FATHER'),
                                               (c.mother_nid, 'HAS_MOTHER')) v(parent, rtype)
                    WHERE up.depth < 10 AND v.parent IS NOT NULL)
                SELECT DISTINCT up.child_nid, up.parent_nid, up.rtype, {cols('p')},
                       c.brn AS c_brn, c.full_name AS c_full_name, c.gender AS c_gender,
                       c.blood_group AS c_blood_group, c.dob AS c_dob, c.religion AS c_religion,
                       c.perm_address AS c_perm_address, c.pres_address AS c_pres_address
                FROM up JOIN citizen p ON p.nid = up.parent_nid
                        JOIN citizen c ON c.nid = up.child_nid) t"""
    if op == "descendants":
        return f"""
            SELECT t.* FROM unnest({lit(a)}) AS u(nid)
            CROSS JOIN LATERAL (
                WITH RECURSIVE down(child_nid, parent_nid, rtype, depth) AS (
                    SELECT k.nid, u.nid COLLATE "C", k.rtype, 1
                    FROM (SELECT nid, 'HAS_FATHER' AS rtype FROM citizen WHERE father_nid = u.nid
                          UNION ALL
                          SELECT nid, 'HAS_MOTHER' FROM citizen WHERE mother_nid = u.nid) k
                  UNION ALL
                    SELECT k.nid, d.child_nid, k.rtype, d.depth + 1
                    FROM down d
                    CROSS JOIN LATERAL (
                        SELECT nid, 'HAS_FATHER' AS rtype FROM citizen WHERE father_nid = d.child_nid
                        UNION ALL
                        SELECT nid, 'HAS_MOTHER' FROM citizen WHERE mother_nid = d.child_nid) k
                    WHERE d.depth < 10)
                SELECT DISTINCT d.child_nid, d.parent_nid, d.rtype, {cols('c')},
                       p.brn AS p_brn, p.full_name AS p_full_name, p.gender AS p_gender,
                       p.blood_group AS p_blood_group, p.dob AS p_dob, p.religion AS p_religion,
                       p.perm_address AS p_perm_address, p.pres_address AS p_pres_address
                FROM down d JOIN citizen c ON c.nid = d.child_nid
                            JOIN citizen p ON p.nid = d.parent_nid) t"""
    if op in ("path", "path_none"):
        return f"""
            SELECT p.i, u.ord, {cols('c')}
            FROM unnest({lit(a, 'bigint')}, {lit(b, 'bigint')}) WITH ORDINALITY AS p(a, b, i)
            CROSS JOIN LATERAL unnest(bdcl_path_int(p.a, p.b, 20)) WITH ORDINALITY AS u(nid, ord)
            JOIN citizen c ON c.nid = u.nid::text
            ORDER BY p.i, u.ord"""
    raise ValueError(op)


def pg_engine_ms(engine, sql, serialize=True):
    opts = "ANALYZE, TIMING OFF, FORMAT JSON" + (", SERIALIZE TEXT" if serialize else "")
    plan = engine.q(f"EXPLAIN ({opts}) {sql}")[0][0]
    if isinstance(plan, str):
        plan = json.loads(plan)
    top = plan[0]
    return top["Execution Time"], top["Plan"]["Actual Rows"], top["Planning Time"]


# ---------------------------------------------------------------------------
def groups(params):
    out = [("profile", "profile", params["profile"]),
           ("inheritors", "inheritors", params["inheritors"]),
           ("birth_audit", "birth_audit", params["birth_audit"]),
           ("ancestors", "ancestors", params["family_tree"]),
           ("descendants", "descendants", params["family_tree"])]
    for hop, pairs in params["path"].items():
        out.append((f"path_{hop}", "path_none" if hop == "none" else "path", pairs))
    return out


def run(engine_name, tag, reps):
    from bench_engines import Neo, Postgres
    params = json.loads(PARAMS.read_text(encoding="utf-8"))
    engine = Neo() if engine_name == "neo4j" else Postgres()
    out = {"engine": engine_name, "version": engine.version(), "reps": reps, "warm_runs": WARM,
           "started": time.strftime("%Y-%m-%d %H:%M:%S"), "ops": {}}
    if engine_name == "pg":
        # A statement over 300 inputs has a large estimated cost, which makes PostgreSQL
        # compile it (JIT) for about 250 ms. The single statements of the application
        # are far below that threshold and are never compiled, so JIT is switched off here.
        engine.x("SET jit = off")
        out["jit"] = "off for this measurement; never triggered by the single statements"
    for label, op, rows in groups(params):
        if engine_name == "neo4j":
            for _ in range(WARM):
                neo_engine_ms(engine.session, NEO[op], rows)
            got = [neo_engine_ms(engine.session, NEO[op], rows) for _ in range(reps)]
            ms = [g[0] for g in got]
            extra = {"rows_out": got[0][1], "hops_total": got[0][2]}
        else:
            sql = pg_sql(op, rows)
            for _ in range(WARM):
                pg_engine_ms(engine, sql)
            got = [pg_engine_ms(engine, sql) for _ in range(reps)]
            bare = [pg_engine_ms(engine, sql, serialize=False)[0] for _ in range(reps)]
            ms = [g[0] for g in got]
            extra = {"rows_out": got[0][1],
                     "planning_ms": round(statistics.median(g[2] for g in got), 3),
                     "per_input_us_without_serialize": round(1000 * statistics.median(bare) / len(rows), 2)}
        med = statistics.median(ms)
        out["ops"][label] = {"inputs": len(rows), "batch_ms_median": round(med, 3),
                             "batch_ms_min": round(min(ms), 3), "batch_ms_max": round(max(ms), 3),
                             "per_input_us": round(1000 * med / len(rows), 2), **extra}
        print(f"{label:14} {out['ops'][label]}", flush=True)
    engine.close()
    dest = RESULTS / f"bench_server_{engine_name}_{tag}.json"
    dest.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print("wrote", dest)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=("neo4j", "pg"), required=True)
    ap.add_argument("--tag", default="c")
    ap.add_argument("--reps", type=int, default=15)
    a = ap.parse_args()
    run(a.engine, a.tag, a.reps)
