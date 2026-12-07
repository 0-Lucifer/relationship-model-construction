"""
Add an integer-keyed copy of the edge table to the PostgreSQL baseline.

Every NID is thirteen digits with no leading zero, so it fits a bigint. A
bigint key is 8 bytes where the text key is 14, and it compares faster. The
path search (bench_engines.PATH_FUNCTION) reads only this table.

    python experiments/containers.py up pg
    python experiments/pg_int_edges.py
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

SQL = """
    DROP TABLE IF EXISTS edge_i;
    CREATE TABLE edge_i AS SELECT src::bigint AS src, dst::bigint AS dst FROM edge;
    ALTER TABLE edge_i ALTER COLUMN src SET NOT NULL, ALTER COLUMN dst SET NOT NULL;
    CREATE INDEX edge_i_src ON edge_i (src) INCLUDE (dst);
"""


async def main():
    conn = await asyncpg.connect(host="127.0.0.1", port=PG["port"], user="postgres",
                                 password=env()["BENCH_PG_PASSWORD"], database="bdcl",
                                 command_timeout=3600)
    bad = await conn.fetchval("SELECT count(*) FROM citizen WHERE nid !~ '^[1-9][0-9]{12}$'")
    if bad:
        raise SystemExit(f"{bad} NIDs are not thirteen digits; a bigint key would not round-trip")
    t = time.time()
    await conn.execute(SQL)
    await conn.execute("VACUUM (ANALYZE) edge_i")
    out = {
        "seconds": round(time.time() - t, 1),
        "edge_rows": await conn.fetchval("SELECT count(*) FROM edge"),
        "edge_i_rows": await conn.fetchval("SELECT count(*) FROM edge_i"),
        "sizes": {r["relname"]: r["size"] for r in await conn.fetch("""
            SELECT c.relname, pg_size_pretty(pg_total_relation_size(c.oid)) AS size
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY 1""")},
        "database_size": await conn.fetchval("SELECT pg_size_pretty(pg_database_size('bdcl'))"),
    }
    await conn.close()
    (HERE / "results" / "pg_int_edges.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))
    if out["edge_rows"] != out["edge_i_rows"]:
        raise SystemExit("ROW COUNT MISMATCH")


if __name__ == "__main__":
    asyncio.run(main())
