"""
Build a copy of the graph in a Docker Neo4j, using the project's own importer.

The benchmark and the audit test must not touch the working database, and the
comparison with PostgreSQL is only fair if both engines run under the same
conditions. This loads the same CSV with the same loader (neo4j_import.py)
into a container. The loader is pointed at the container by overriding its
connection settings in memory; the file itself is not changed.

It refuses to run against anything except the benchmark container.

    python experiments/neo4j_replica.py
"""
import json
import sys
import time
from pathlib import Path

from neo4j import GraphDatabase

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from containers import NEO, env, up               # noqa: E402
from graph_store import CSV_PATH                  # noqa: E402
import neo4j_import as loader                     # noqa: E402

EXPECTED = {"citizens": 5130495, "has_father": 4347936, "has_mother": 4347936,
            "married_to": 1466062}


def counts(uri, password):
    d = GraphDatabase.driver(uri, auth=("neo4j", password))
    with d.session(database="neo4j") as s:
        out = {
            "citizens": s.run("MATCH (c:Citizen) RETURN count(c) AS n").single()["n"],
            "has_father": s.run("MATCH ()-[r:HAS_FATHER]->() RETURN count(r) AS n").single()["n"],
            "has_mother": s.run("MATCH ()-[r:HAS_MOTHER]->() RETURN count(r) AS n").single()["n"],
            "married_to": s.run("MATCH ()-[r:MARRIED_TO]->() RETURN count(r) AS n").single()["n"],
        }
    d.close()
    return out


def main():
    up("neo4j")
    uri = f"bolt://127.0.0.1:{NEO['bolt']}"
    password = env()["BENCH_NEO4J_PASSWORD"]
    assert uri.endswith(":57687"), "this script only writes to the benchmark container"

    have = counts(uri, password)
    if have == EXPECTED:
        print("replica already complete:", have)
        return

    loader.URI, loader.USERNAME, loader.PASSWORD, loader.DATABASE = uri, "neo4j", password, "neo4j"
    t = time.time()
    loader.import_data(str(CSV_PATH))
    seconds = round(time.time() - t, 1)

    have = counts(uri, password)
    out = {"counts": have, "import_seconds": seconds, "image": NEO["image"]}
    (HERE / "results" / "neo4j_replica.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))
    if have != EXPECTED:
        raise SystemExit(f"COUNT MISMATCH: {have}")
    print("replica matches the working database")


if __name__ == "__main__":
    main()
