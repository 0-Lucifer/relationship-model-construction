"""
The two sides of the benchmark: the Cypher that app.py runs, and its SQL twin.

Every method returns a small canonical answer (a count, a sorted list of NIDs,
a path length) so the two engines can be compared before timings are trusted.

The Neo4j side runs one statement per method, the way the benchmark needs it.
The application spreads some of this work over more statements (the path
route also fetches the two people and the parents of both, for example), so
these are the database statements of the routes and not the routes themselves.
"""
import asyncio
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from containers import NEO, PG, env                # noqa: E402

CTE_TIMEOUT_S = 10
FIELDS = ["nid", "brn", "full_name", "gender", "blood_group", "dob", "religion",
          "perm_address", "pres_address"]


def cols(alias):
    return ", ".join(f"{alias}.{f}" for f in FIELDS)


# ---------------------------------------------------------------------------
# Neo4j: the Cypher of app.py
# ---------------------------------------------------------------------------
class Neo:
    name = "neo4j"

    def __init__(self):
        from neo4j import GraphDatabase, READ_ACCESS
        self.driver = GraphDatabase.driver(f"bolt://127.0.0.1:{NEO['bolt']}",
                                           auth=("neo4j", env()["BENCH_NEO4J_PASSWORD"]))
        self.session = self.driver.session(database="neo4j", default_access_mode=READ_ACCESS)
        self.server_ms = 0.0

    def close(self):
        self.session.close()
        self.driver.close()

    def q(self, cypher, **params):
        result = self.session.run(cypher, **params)
        rows = list(result)
        s = result.consume()
        self.server_ms += (s.result_available_after or 0) + (s.result_consumed_after or 0)
        return rows

    def version(self):
        return self.q("CALL dbms.components() YIELD versions RETURN versions[0] AS v")[0]["v"]

    def profile(self, nid):
        rows = self.q("MATCH (c:Citizen {nid: $nid}) RETURN properties(c) AS c", nid=nid)
        return rows[0]["c"]["brn"]

    def nid_prefix(self, q):
        rows = self.q("MATCH (c:Citizen) WHERE c.nid STARTS WITH $q "
                      "RETURN properties(c) AS citizen LIMIT 20", q=q)
        assert all(r["citizen"]["nid"].startswith(q) for r in rows)
        return len(rows)

    def name_search(self, q):
        rows = self.q("MATCH (c:Citizen) WHERE toLower(c.full_name) CONTAINS toLower($q) "
                      "RETURN properties(c) AS citizen LIMIT 20", q=q)
        return len(rows)

    name_hit = name_miss = name_search

    def count_prefix(self, q):
        return self.q("MATCH (c:Citizen) WHERE c.nid STARTS WITH $q RETURN count(c) AS n", q=q)[0]["n"]

    def count_name(self, q):
        return self.q("MATCH (c:Citizen) WHERE toLower(c.full_name) CONTAINS toLower($q) "
                      "RETURN count(c) AS n", q=q)[0]["n"]

    def inheritors(self, nid):
        rows = self.q("MATCH (child:Citizen)-[:HAS_FATHER|HAS_MOTHER]->(parent:Citizen {nid: $nid}) "
                      "RETURN properties(child) AS child ORDER BY child.dob", nid=nid)
        return sorted(r["child"]["nid"] for r in rows)

    def birth_audit(self, father, mother):
        rows = self.q("MATCH (child:Citizen)-[:HAS_FATHER]->(f:Citizen {nid: $father_nid}), "
                      "(child)-[:HAS_MOTHER]->(m:Citizen {nid: $mother_nid}) "
                      "RETURN properties(child) AS child ORDER BY child.dob",
                      father_nid=father, mother_nid=mother)
        return sorted(r["child"]["nid"] for r in rows)

    def family_tree(self, nid):
        """The database work of get_family_tree, query for query."""
        nodes = {nid}
        self.q("MATCH (c:Citizen {nid: $nid}) RETURN c", nid=nid)
        root_parents = set()
        for r in self.q("""
            MATCH path = (c:Citizen {nid: $nid})-[:HAS_FATHER|HAS_MOTHER*1..10]->(ancestor)
            UNWIND relationships(path) AS rel
            WITH startNode(rel) AS child, endNode(rel) AS parent, type(rel) AS rtype
            RETURN DISTINCT child.nid AS child_nid, parent.nid AS parent_nid,
                            properties(parent) AS parent_props,
                            properties(child) AS child_props, rtype""", nid=nid):
            nodes.update((r["child_nid"], r["parent_nid"]))
            if r["child_nid"] == nid:
                root_parents.add(r["parent_nid"])
        for r in self.q("""
            MATCH path = (desc)-[:HAS_FATHER|HAS_MOTHER*1..10]->(c:Citizen {nid: $nid})
            UNWIND relationships(path) AS rel
            WITH startNode(rel) AS child, endNode(rel) AS parent, type(rel) AS rtype
            RETURN DISTINCT child.nid AS child_nid, parent.nid AS parent_nid,
                            properties(child) AS child_props,
                            properties(parent) AS parent_props, rtype""", nid=nid):
            nodes.update((r["child_nid"], r["parent_nid"]))
        spouses = [r["spouse"]["nid"] for r in self.q(
            "MATCH (c:Citizen {nid: $nid})-[:MARRIED_TO]-(spouse) RETURN spouse", nid=nid)]
        nodes.update(spouses)
        for r in self.q("""
            MATCH (c:Citizen {nid: $nid})-[:HAS_FATHER]->(f)<-[:HAS_FATHER]-(sib)
            WHERE sib.nid <> $nid
            RETURN DISTINCT sib, f.nid AS via_parent, 'HAS_FATHER' AS via_rel
            UNION
            MATCH (c:Citizen {nid: $nid})-[:HAS_MOTHER]->(m)<-[:HAS_MOTHER]-(sib)
            WHERE sib.nid <> $nid
            RETURN DISTINCT sib, m.nid AS via_parent, 'HAS_MOTHER' AS via_rel""", nid=nid):
            nodes.add(r["sib"]["nid"])
        for r in self.q("""
            MATCH (c:Citizen {nid: $nid})-[:HAS_FATHER]->(f)<-[:HAS_FATHER]-(uncle)
            WHERE uncle.nid <> $nid
            MATCH (cousin)-[:HAS_FATHER|HAS_MOTHER]->(uncle)
            RETURN DISTINCT cousin, uncle.nid AS uncle_nid
            UNION
            MATCH (c:Citizen {nid: $nid})-[:HAS_MOTHER]->(m)<-[:HAS_MOTHER]-(aunt)
            WHERE aunt.nid <> $nid
            MATCH (cousin)-[:HAS_FATHER|HAS_MOTHER]->(aunt)
            RETURN DISTINCT cousin, aunt.nid AS uncle_nid""", nid=nid):
            nodes.add(r["cousin"]["nid"])
        uncles = set()
        for r in self.q("""
            MATCH (c:Citizen {nid: $nid})-[:HAS_FATHER|HAS_MOTHER]->(parent)
                  -[:HAS_FATHER|HAS_MOTHER]->(gp)<-[ur:HAS_FATHER|HAS_MOTHER]-(uncle)
            WHERE uncle.nid <> parent.nid AND uncle.nid <> $nid
            RETURN DISTINCT uncle, gp.nid AS gp_nid, type(ur) AS uncle_rel""", nid=nid):
            uncles.add(r["uncle"]["nid"])
        nodes.update(uncles)
        if uncles:
            for r in self.q("""
                UNWIND $uncles AS u_nid
                MATCH (cousin)-[cr:HAS_FATHER|HAS_MOTHER]->(uncle:Citizen {nid: u_nid})
                WHERE cousin.nid <> $nid
                RETURN DISTINCT cousin, u_nid AS uncle_nid, type(cr) AS cousin_rel""",
                            uncles=sorted(uncles), nid=nid):
                nodes.add(r["cousin"]["nid"])
        for r in self.q("""
            UNWIND $nids AS fam_nid
            MATCH (c:Citizen {nid: fam_nid})-[:MARRIED_TO]-(sp)
            RETURN c.nid AS from_nid, sp AS spouse""", nids=sorted(set(spouses) | root_parents)):
            nodes.add(r["spouse"]["nid"])
        self.q("""
            UNWIND $nids AS wanted
            MATCH (c:Citizen {nid: wanted})
            OPTIONAL MATCH (c)-[:HAS_FATHER]->(f)
            OPTIONAL MATCH (c)-[:HAS_MOTHER]->(m)
            RETURN c.nid AS nid, f.nid AS father, m.nid AS mother""", nids=sorted(nodes))
        return sorted(nodes)

    def path(self, a, b):
        rows = self.q("""
            MATCH (a:Citizen {nid: $nid1}), (b:Citizen {nid: $nid2})
            MATCH path = shortestPath((a)-[:HAS_FATHER|HAS_MOTHER|MARRIED_TO*..20]-(b))
            RETURN [n IN nodes(path) | properties(n)] AS path_nodes,
                   [r IN relationships(path) |
                     {type: type(r), start: startNode(r).nid, end: endNode(r).nid}] AS path_rels""",
                      nid1=a, nid2=b)
        return len(rows[0]["path_rels"]) if rows else None


# ---------------------------------------------------------------------------
# PostgreSQL: the relational twins
# ---------------------------------------------------------------------------
# Two versions of the same bidirectional breadth-first search.
#
# PATH_FUNCTION is the one the benchmark reports. It reads the integer-keyed
# edge table (pg_int_edges.py), keeps the two searches in arrays, and removes
# people it has already reached with one hash aggregate per level.
#
# PATH_FUNCTION_TEMP is the first version: text keys, two temporary tables that
# are emptied on every call, INSERT ... ON CONFLICT to drop repeats. It is kept
# so that the gain from the rewrite can be measured (Postgres.path_temp).
PATH_FUNCTION = """
CREATE OR REPLACE FUNCTION bdcl_path_int(a bigint, b bigint, max_hops int DEFAULT 20)
RETURNS bigint[] LANGUAGE plpgsql STABLE AS $fn$
DECLARE
    fa bigint[] := ARRAY[a];             -- frontier growing from a
    fb bigint[] := ARRAY[b];             -- frontier growing from b
    xa bigint[] := ARRAY[a];             -- frontier of a plus the level before it
    xb bigint[] := ARRAY[b];
    va bigint[] := ARRAY[a];             -- everyone reached from a, level after level
    vb bigint[] := ARRAY[b];
    pa bigint[] := ARRAY[NULL::bigint];  -- pa[i] is the person from whom va[i] was reached
    pb bigint[] := ARRAY[NULL::bigint];
    oa int[] := ARRAY[0];                -- oa[d + 1] is the number of people closer to a than level d
    ob int[] := ARRAY[0];
    nf bigint[];
    np bigint[];
    da int := 0;
    db int := 0;
    meet bigint;
    cur bigint;
    lvl int;
    pos int;
    left_part bigint[] := '{}';
    right_part bigint[] := '{}';
BEGIN
    IF a = b THEN
        RETURN ARRAY[a];
    END IF;
    LOOP
        IF da + db >= max_hops THEN
            RETURN NULL;
        END IF;
        -- Grow the smaller side by one level. A neighbour of the frontier that was
        -- seen before can only sit in the frontier or in the level before it, so
        -- those two levels are the only ones that have to be excluded.
        IF cardinality(fa) <= cardinality(fb) THEN
            SELECT array_agg(s.dst), array_agg(s.src) INTO nf, np
            FROM (SELECT u.dst, min(u.src) AS src, bool_or(u.old) AS old
                  FROM (SELECT e.dst, e.src, false AS old FROM edge_i e WHERE e.src = ANY (fa)
                        UNION ALL
                        SELECT x, NULL, true FROM unnest(xa) AS x) u
                  GROUP BY u.dst) s
            WHERE NOT s.old;
            IF nf IS NULL THEN
                RETURN NULL;
            END IF;
            da := da + 1;
            oa := oa || cardinality(va);
            va := va || nf;
            pa := pa || np;
            xa := fa || nf;
            fa := nf;
        ELSE
            SELECT array_agg(s.dst), array_agg(s.src) INTO nf, np
            FROM (SELECT u.dst, min(u.src) AS src, bool_or(u.old) AS old
                  FROM (SELECT e.dst, e.src, false AS old FROM edge_i e WHERE e.src = ANY (fb)
                        UNION ALL
                        SELECT x, NULL, true FROM unnest(xb) AS x) u
                  GROUP BY u.dst) s
            WHERE NOT s.old;
            IF nf IS NULL THEN
                RETURN NULL;
            END IF;
            db := db + 1;
            ob := ob || cardinality(vb);
            vb := vb || nf;
            pb := pb || np;
            xb := fb || nf;
            fb := nf;
        END IF;
        -- the two searches can first meet only on their outermost levels
        SELECT i.x INTO meet
        FROM (SELECT x FROM unnest(fa) AS x INTERSECT SELECT x FROM unnest(fb) AS x) i LIMIT 1;
        EXIT WHEN meet IS NOT NULL;
    END LOOP;

    -- walk back to a, then forward to b, one level at a time
    cur := meet;
    lvl := da;
    LOOP
        left_part := cur || left_part;
        EXIT WHEN lvl = 0;
        pos := oa[lvl + 1] + array_position(va[oa[lvl + 1] + 1 : oa[lvl + 1] + cardinality(va)], cur);
        cur := pa[pos];
        lvl := lvl - 1;
    END LOOP;
    cur := meet;
    lvl := db;
    LOOP
        EXIT WHEN lvl = 0;
        pos := ob[lvl + 1] + array_position(vb[ob[lvl + 1] + 1 : ob[lvl + 1] + cardinality(vb)], cur);
        cur := pb[pos];
        lvl := lvl - 1;
        right_part := right_part || cur;
    END LOOP;
    RETURN left_part || right_part;
END
$fn$;
"""

PATH_FUNCTION_TEMP = """
CREATE OR REPLACE FUNCTION bdcl_shortest_path(a text, b text, max_hops int DEFAULT 20)
RETURNS text[] LANGUAGE plpgsql AS $fn$
DECLARE
    fa text[] := ARRAY[a];          -- frontier growing from a
    fb text[] := ARRAY[b];          -- frontier growing from b
    da int := 0;
    db int := 0;
    meet text;
    cur text;
    left_part text[] := '{}';
    right_part text[] := '{}';
BEGIN
    IF a = b THEN
        RETURN ARRAY[a];
    END IF;
    TRUNCATE sp_va, sp_vb;
    INSERT INTO sp_va VALUES (a, NULL, 0);
    INSERT INTO sp_vb VALUES (b, NULL, 0);
    LOOP
        IF da + db >= max_hops THEN
            RETURN NULL;
        END IF;
        -- always grow the smaller side by one level
        IF cardinality(fa) <= cardinality(fb) THEN
            WITH ins AS (
                INSERT INTO sp_va (nid, prev, d)
                SELECT DISTINCT ON (e.dst) e.dst, e.src, da + 1
                FROM edge e WHERE e.src = ANY (fa)
                ON CONFLICT (nid) DO NOTHING
                RETURNING nid)
            SELECT array_agg(nid) INTO fa FROM ins;
            da := da + 1;
            IF fa IS NULL THEN
                RETURN NULL;
            END IF;
            SELECT v.nid INTO meet FROM sp_vb v WHERE v.nid = ANY (fa) LIMIT 1;
        ELSE
            WITH ins AS (
                INSERT INTO sp_vb (nid, prev, d)
                SELECT DISTINCT ON (e.dst) e.dst, e.src, db + 1
                FROM edge e WHERE e.src = ANY (fb)
                ON CONFLICT (nid) DO NOTHING
                RETURNING nid)
            SELECT array_agg(nid) INTO fb FROM ins;
            db := db + 1;
            IF fb IS NULL THEN
                RETURN NULL;
            END IF;
            SELECT v.nid INTO meet FROM sp_va v WHERE v.nid = ANY (fb) LIMIT 1;
        END IF;
        EXIT WHEN meet IS NOT NULL;
    END LOOP;

    -- walk back to a, then forward to b
    cur := meet;
    WHILE cur IS NOT NULL LOOP
        left_part := cur || left_part;
        SELECT prev INTO cur FROM sp_va WHERE nid = cur;
    END LOOP;
    SELECT prev INTO cur FROM sp_vb WHERE nid = meet;
    WHILE cur IS NOT NULL LOOP
        right_part := right_part || cur;
        SELECT prev INTO cur FROM sp_vb WHERE nid = cur;
    END LOOP;
    RETURN left_part || right_part;
END
$fn$;
"""


class Postgres:
    name = "pg"

    def __init__(self, create_function=True):
        import asyncpg
        self.asyncpg = asyncpg
        self.loop = asyncio.new_event_loop()
        self.conn = self.loop.run_until_complete(asyncpg.connect(
            host="127.0.0.1", port=PG["port"], user="postgres",
            password=env()["BENCH_PG_PASSWORD"], database="bdcl"))
        self.server_ms = 0.0
        if create_function:          # concurrent clients must not all redefine them
            self.x(PATH_FUNCTION)
            self.x(PATH_FUNCTION_TEMP)
        for t in ("sp_va", "sp_vb"):
            self.x(f'CREATE TEMP TABLE IF NOT EXISTS {t} '
                   f'(nid text COLLATE "C" PRIMARY KEY, prev text, d int)')

    def close(self):
        self.loop.run_until_complete(self.conn.close())

    def x(self, sql):
        return self.loop.run_until_complete(self.conn.execute(sql))

    def q(self, sql, *args, timeout=None):
        return self.loop.run_until_complete(self.conn.fetch(sql, *args, timeout=timeout))

    def version(self):
        return self.q("SHOW server_version")[0][0]

    def profile(self, nid):
        return self.q(f"SELECT {cols('c')} FROM citizen c WHERE c.nid = $1", nid)[0]["brn"]

    def nid_prefix(self, q):
        # the half-open range [q, q + highest character) is the prefix search
        rows = self.q(f"SELECT {cols('c')} FROM citizen c "
                      f"WHERE c.nid >= $1 AND c.nid < $2 LIMIT 20", q, q + "~")
        assert all(r["nid"].startswith(q) for r in rows)
        return len(rows)

    def name_search(self, q):
        rows = self.q(f"SELECT {cols('c')} FROM citizen c "
                      f"WHERE lower(c.full_name) LIKE '%' || lower($1) || '%' LIMIT 20", q)
        return len(rows)

    name_hit = name_miss = name_search

    def count_prefix(self, q):
        return self.q("SELECT count(*) FROM citizen c WHERE c.nid >= $1 AND c.nid < $2", q, q + "~")[0][0]

    def count_name(self, q):
        return self.q("SELECT count(*) FROM citizen c "
                      "WHERE lower(c.full_name) LIKE '%' || lower($1) || '%'", q)[0][0]

    def inheritors(self, nid):
        rows = self.q(f"""
            SELECT * FROM (
                SELECT {cols('c')} FROM citizen c WHERE c.father_nid = $1
                UNION ALL
                SELECT {cols('c')} FROM citizen c WHERE c.mother_nid = $1) k
            ORDER BY dob""", nid)
        return sorted(r["nid"] for r in rows)

    def birth_audit(self, father, mother):
        rows = self.q(f"SELECT {cols('c')} FROM citizen c "
                      f"WHERE c.father_nid = $1 AND c.mother_nid = $2 ORDER BY c.dob", father, mother)
        return sorted(r["nid"] for r in rows)

    def path(self, a, b):
        """Bidirectional breadth-first search in PL/pgSQL, then the people on the path."""
        rows = self.q(f"""
            SELECT u.ord, {cols('c')}
            FROM unnest(bdcl_path_int($1::bigint, $2::bigint, 20)) WITH ORDINALITY AS u(nid, ord)
            JOIN citizen c ON c.nid = u.nid::text ORDER BY u.ord""", int(a), int(b))
        return len(rows) - 1 if rows else None

    def path_temp(self, a, b):
        """The first version of the search: text keys and temporary tables."""
        rows = self.q(f"""
            SELECT u.ord, {cols('c')}
            FROM unnest(bdcl_shortest_path($1, $2, 20)) WITH ORDINALITY AS u(nid, ord)
            JOIN citizen c ON c.nid = u.nid ORDER BY u.ord""", a, b)
        return len(rows) - 1 if rows else None

    def path_cte(self, a, b):
        """The textbook recursive query: grow paths level by level, stop at the first hit."""
        try:
            rows = self.q(f"""
                WITH RECURSIVE w(nid, d, path) AS (
                    SELECT $1::text COLLATE "C", 0, ARRAY[$1::text COLLATE "C"]
                  UNION ALL
                    SELECT e.dst, w.d + 1, w.path || e.dst::text
                    FROM w JOIN edge e ON e.src = w.nid
                    WHERE w.d < 20 AND e.dst <> ALL (w.path))
                SELECT u.ord, {cols('c')}
                FROM (SELECT path FROM w WHERE nid = $2 LIMIT 1) hit
                CROSS JOIN LATERAL unnest(hit.path) WITH ORDINALITY AS u(nid, ord)
                JOIN citizen c ON c.nid = u.nid ORDER BY u.ord""", a, b, timeout=CTE_TIMEOUT_S)
        except (asyncio.TimeoutError, self.asyncpg.exceptions.QueryCanceledError):
            self.loop.run_until_complete(asyncio.sleep(0.2))
            return "timeout"
        return len(rows) - 1 if rows else None

    def family_tree(self, nid):
        """The same ten round trips as the Neo4j side, in SQL."""
        nodes = {nid}
        self.q(f"SELECT {cols('c')} FROM citizen c WHERE c.nid = $1", nid)
        root_parents = set()
        for r in self.q(f"""
            WITH RECURSIVE up(child_nid, parent_nid, rtype, depth) AS (
                SELECT c.nid, v.parent, v.rtype, 1
                FROM citizen c
                CROSS JOIN LATERAL (VALUES (c.father_nid, 'HAS_FATHER'),
                                           (c.mother_nid, 'HAS_MOTHER')) v(parent, rtype)
                WHERE c.nid = $1 AND v.parent IS NOT NULL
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
                    JOIN citizen c ON c.nid = up.child_nid""", nid):
            nodes.update((r["child_nid"], r["parent_nid"]))
            if r["child_nid"] == nid:
                root_parents.add(r["parent_nid"])
        for r in self.q(f"""
            WITH RECURSIVE down(child_nid, parent_nid, rtype, depth) AS (
                SELECT k.nid, $1::text COLLATE "C", k.rtype, 1
                FROM (SELECT nid, 'HAS_FATHER' AS rtype FROM citizen WHERE father_nid = $1
                      UNION ALL
                      SELECT nid, 'HAS_MOTHER' FROM citizen WHERE mother_nid = $1) k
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
                        JOIN citizen p ON p.nid = d.parent_nid""", nid):
            nodes.update((r["child_nid"], r["parent_nid"]))
        spouses = [r["nid"] for r in self.q(f"""
            SELECT {cols('c')} FROM marriage m JOIN citizen c ON c.nid = m.b_nid WHERE m.a_nid = $1
            UNION ALL
            SELECT {cols('c')} FROM marriage m JOIN citizen c ON c.nid = m.a_nid WHERE m.b_nid = $1""",
                                            nid)]
        nodes.update(spouses)
        for r in self.q(f"""
            SELECT {cols('s')}, r.father_nid AS via_parent, 'HAS_FATHER' AS via_rel
            FROM citizen r JOIN citizen s ON s.father_nid = r.father_nid
            WHERE r.nid = $1 AND s.nid <> $1
            UNION
            SELECT {cols('s')}, r.mother_nid, 'HAS_MOTHER'
            FROM citizen r JOIN citizen s ON s.mother_nid = r.mother_nid
            WHERE r.nid = $1 AND s.nid <> $1""", nid):
            nodes.add(r["nid"])
        for r in self.q(f"""
            SELECT {cols('k')}, k.via AS uncle_nid FROM citizen r
            JOIN citizen u ON u.father_nid = r.father_nid AND u.nid <> $1
            CROSS JOIN LATERAL (
                SELECT c.*, u.nid AS via FROM citizen c WHERE c.father_nid = u.nid
                UNION ALL
                SELECT c.*, u.nid FROM citizen c WHERE c.mother_nid = u.nid) k
            WHERE r.nid = $1
            UNION
            SELECT {cols('k')}, k.via FROM citizen r
            JOIN citizen u ON u.mother_nid = r.mother_nid AND u.nid <> $1
            CROSS JOIN LATERAL (
                SELECT c.*, u.nid AS via FROM citizen c WHERE c.father_nid = u.nid
                UNION ALL
                SELECT c.*, u.nid FROM citizen c WHERE c.mother_nid = u.nid) k
            WHERE r.nid = $1""", nid):
            nodes.add(r["nid"])
        uncles = set()
        for r in self.q(f"""
            SELECT DISTINCT {cols('u')}, u.gp_nid, u.uncle_rel
            FROM citizen r
            CROSS JOIN LATERAL (VALUES (r.father_nid), (r.mother_nid)) pr(pnid)
            JOIN citizen p ON p.nid = pr.pnid
            CROSS JOIN LATERAL (VALUES (p.father_nid), (p.mother_nid)) g(gnid)
            CROSS JOIN LATERAL (
                SELECT c.*, g.gnid AS gp_nid, 'HAS_FATHER' AS uncle_rel
                FROM citizen c WHERE c.father_nid = g.gnid
                UNION ALL
                SELECT c.*, g.gnid, 'HAS_MOTHER' FROM citizen c WHERE c.mother_nid = g.gnid) u
            WHERE r.nid = $1 AND u.nid <> p.nid AND u.nid <> $1""", nid):
            uncles.add(r["nid"])
        nodes.update(uncles)
        if uncles:
            for r in self.q(f"""
                SELECT DISTINCT {cols('k')}, k.uncle_nid, k.cousin_rel
                FROM unnest($1::text[]) AS un(u_nid)
                CROSS JOIN LATERAL (
                    SELECT c.*, un.u_nid AS uncle_nid, 'HAS_FATHER' AS cousin_rel
                    FROM citizen c WHERE c.father_nid = un.u_nid
                    UNION ALL
                    SELECT c.*, un.u_nid, 'HAS_MOTHER' FROM citizen c WHERE c.mother_nid = un.u_nid) k
                WHERE k.nid <> $2""", sorted(uncles), nid):
                nodes.add(r["nid"])
        for r in self.q(f"""
            SELECT f.fam_nid AS from_nid, {cols('c')}
            FROM unnest($1::text[]) AS f(fam_nid)
            CROSS JOIN LATERAL (
                SELECT b_nid AS sp FROM marriage WHERE a_nid = f.fam_nid
                UNION ALL
                SELECT a_nid FROM marriage WHERE b_nid = f.fam_nid) m
            JOIN citizen c ON c.nid = m.sp""", sorted(set(spouses) | root_parents)):
            nodes.add(r["nid"])
        self.q("SELECT nid, father_nid AS father, mother_nid AS mother FROM citizen "
               "WHERE nid = ANY($1::text[])", sorted(nodes))
        return sorted(nodes)
