"""
Load the same CSV into PostgreSQL as the relational baseline.

The schema is the one a database designer would reasonably choose for this
workload, so the baseline is not a straw man:

  citizen   one row per person, with the same nine properties Neo4j stores,
            plus father_nid and mother_nid (indexed)
  marriage  one row per married couple (the unordered pair, as in Neo4j)
  edge      every link in both directions (child->parent, parent->child,
            spouse<->spouse) with a covering index on the source, so a
            traversal step is one index-only probe

Keys keep the type they have in Neo4j (text). They use the "C" collation so
the primary-key index can serve the NID prefix search. Like Neo4j, there is no
text index on full_name.

The CSV is opened read-only.

    python experiments/containers.py up pg
    python experiments/pg_setup.py
"""
import asyncio
import json
import sys
import time
from pathlib import Path

import asyncpg

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from containers import PG, env                    # noqa: E402
from graph_store import CSV_PATH                  # noqa: E402

COLUMNS = ["nid", "brn", "full_name", "gender", "blood_group", "dob", "religion",
           "father_name", "mother_name", "father_nid", "mother_nid", "spouse_nid",
           "perm_address", "pres_address", "is_migrated"]

STEPS = [
    ("citizen", """
        CREATE TABLE citizen (
            nid          text COLLATE "C" NOT NULL,
            brn          text NOT NULL,
            full_name    text NOT NULL,
            gender       text NOT NULL,
            blood_group  text,
            dob          text NOT NULL,
            religion     text,
            perm_address text,
            pres_address text,
            father_nid   text COLLATE "C",
            mother_nid   text COLLATE "C"
        );
        INSERT INTO citizen
        SELECT nid, brn, full_name, gender, blood_group, dob, religion,
               perm_address, pres_address,
               NULLIF(father_nid, ''), NULLIF(mother_nid, '')
        FROM staging;
        ALTER TABLE citizen ADD PRIMARY KEY (nid);
        CREATE INDEX citizen_father ON citizen (father_nid);
        CREATE INDEX citizen_mother ON citizen (mother_nid);
    """),
    ("marriage", """
        CREATE TABLE marriage (
            a_nid text COLLATE "C" NOT NULL,
            b_nid text COLLATE "C" NOT NULL
        );
        INSERT INTO marriage
        SELECT DISTINCT LEAST(nid, sp), GREATEST(nid, sp)
        FROM (SELECT nid, btrim(unnest(string_to_array(spouse_nid, '|'))) AS sp
              FROM staging WHERE spouse_nid <> '') s
        WHERE sp <> '' AND EXISTS (SELECT 1 FROM citizen c WHERE c.nid = s.sp);
        ALTER TABLE marriage ADD PRIMARY KEY (a_nid, b_nid);
        CREATE INDEX marriage_b ON marriage (b_nid);
    """),
    ("edge", """
        -- kind: F/M = up to father/mother, f/m = down from father/mother, S = spouse
        CREATE TABLE edge (
            src  text COLLATE "C" NOT NULL,
            dst  text COLLATE "C" NOT NULL,
            kind "char" NOT NULL
        );
        INSERT INTO edge SELECT nid, father_nid, 'F' FROM citizen WHERE father_nid IS NOT NULL;
        INSERT INTO edge SELECT nid, mother_nid, 'M' FROM citizen WHERE mother_nid IS NOT NULL;
        INSERT INTO edge SELECT father_nid, nid, 'f' FROM citizen WHERE father_nid IS NOT NULL;
        INSERT INTO edge SELECT mother_nid, nid, 'm' FROM citizen WHERE mother_nid IS NOT NULL;
        INSERT INTO edge SELECT a_nid, b_nid, 'S' FROM marriage;
        INSERT INTO edge SELECT b_nid, a_nid, 'S' FROM marriage;
        CREATE INDEX edge_src ON edge (src) INCLUDE (dst, kind);
    """),
]


async def main():
    e = env()
    conn = await asyncpg.connect(host="127.0.0.1", port=PG["port"], user="postgres",
                                 password=e["BENCH_PG_PASSWORD"], database="bdcl",
                                 command_timeout=3600)
    timings = {}
    t = time.time()
    await conn.execute("DROP TABLE IF EXISTS staging, citizen, marriage, edge")
    await conn.execute("CREATE UNLOGGED TABLE staging (" +
                       ", ".join(f"{c} text" for c in COLUMNS) + ")")
    with open(CSV_PATH, "rb") as fh:                       # read-only
        await conn.copy_to_table("staging", source=fh, format="csv", header=True)
    timings["copy"] = round(time.time() - t, 1)
    print(f"copied CSV in {timings['copy']}s", flush=True)

    for name, sql in STEPS:
        t = time.time()
        await conn.execute(sql)
        timings[name] = round(time.time() - t, 1)
        print(f"built {name} in {timings[name]}s", flush=True)

    t = time.time()
    await conn.execute("DROP TABLE staging")
    await conn.execute("VACUUM (ANALYZE)")
    timings["vacuum_analyze"] = round(time.time() - t, 1)

    counts = {
        "citizens": await conn.fetchval("SELECT count(*) FROM citizen"),
        "has_father": await conn.fetchval("SELECT count(father_nid) FROM citizen"),
        "has_mother": await conn.fetchval("SELECT count(mother_nid) FROM citizen"),
        "married_to": await conn.fetchval("SELECT count(*) FROM marriage"),
        "edge_rows": await conn.fetchval("SELECT count(*) FROM edge"),
    }
    sizes = {r["relname"]: r["size"] for r in await conn.fetch("""
        SELECT c.relname, pg_size_pretty(pg_total_relation_size(c.oid)) AS size
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY 1""")}
    settings = {r["name"]: r["setting"] + (r["unit"] or "") for r in await conn.fetch("""
        SELECT name, setting, unit FROM pg_settings
        WHERE name IN ('shared_buffers','effective_cache_size','work_mem','jit',
                       'max_parallel_workers_per_gather','random_page_cost','server_version')""")}
    await conn.close()

    out = {"counts": counts, "table_sizes": sizes, "settings": settings, "seconds": timings}
    (HERE / "results" / "pg_setup.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))

    expected = {"citizens": 5130495, "has_father": 4347936, "has_mother": 4347936,
                "married_to": 1466062}
    bad = {k: (counts[k], v) for k, v in expected.items() if counts[k] != v}
    if bad:
        raise SystemExit(f"COUNT MISMATCH against Neo4j: {bad}")
    print("counts match Neo4j")


if __name__ == "__main__":
    asyncio.run(main())
