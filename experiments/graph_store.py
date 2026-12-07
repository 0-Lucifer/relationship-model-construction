"""
Read the citizen CSV once into compact arrays.

This is the ground truth for the experiments. It is built from the CSV alone:
it does not touch Neo4j, Cypher, or any of the labelling code in app.py, so
whatever is derived from it is independent of the system under test.

The CSV is opened read-only. The arrays are cached outside the repository
(default: ~/bdcl-data, override with the BDCL_DATA environment variable).

    python experiments/graph_store.py        # build the cache and print counts
"""
import csv
import os
import sys
import time
from array import array
from collections import deque
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = Path(os.environ.get("BDCL_CSV", ROOT / "Nid_data_create.csv"))
DATA_DIR = Path(os.environ.get("BDCL_DATA", Path.home() / "bdcl-data"))
CACHE = DATA_DIR / "graph_store.npz"

UP, DOWN, SPOUSE = "U", "D", "S"


def _build():
    """One pass over the CSV, then resolve every NID to a row number."""
    t0 = time.time()
    nid = array("q")
    father_nid = array("q")
    mother_nid = array("q")
    gender = array("b")
    year = array("h")
    dob = []
    sp_src = array("l")      # row number of the person
    sp_nid = array("q")      # NID of each spouse listed on that row

    with open(CSV_PATH, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        head = next(reader)
        col = {name: i for i, name in enumerate(head)}
        c_nid, c_gen, c_dob = col["nid"], col["gender"], col["dob"]
        c_f, c_m, c_s = col["father_nid"], col["mother_nid"], col["spouse_nid"]
        for i, row in enumerate(reader):
            nid.append(int(row[c_nid]))
            father_nid.append(int(row[c_f]) if row[c_f] else 0)
            mother_nid.append(int(row[c_m]) if row[c_m] else 0)
            gender.append(1 if row[c_gen] == "M" else 0)
            d = row[c_dob]
            dob.append(d)
            year.append(int(d[:4]))
            if row[c_s]:
                for part in row[c_s].split("|"):
                    part = part.strip()
                    if part:
                        sp_src.append(i)
                        sp_nid.append(int(part))

    nid = np.frombuffer(nid, dtype=np.int64).copy()
    n = len(nid)
    order = np.argsort(nid, kind="stable")
    sorted_nid = nid[order]
    assert (np.diff(sorted_nid) > 0).all(), "duplicate NID in the CSV"

    def to_idx(values):
        values = np.asarray(values, dtype=np.int64)
        pos = np.searchsorted(sorted_nid, values)
        pos[pos >= n] = 0
        hit = sorted_nid[pos] == values
        out = np.where(hit, order[pos], -1).astype(np.int32)
        return out, hit

    father, f_hit = to_idx(np.frombuffer(father_nid, dtype=np.int64))
    mother, m_hit = to_idx(np.frombuffer(mother_nid, dtype=np.int64))
    f_given = np.frombuffer(father_nid, dtype=np.int64) != 0
    m_given = np.frombuffer(mother_nid, dtype=np.int64) != 0
    dangling = int((f_given & ~f_hit).sum() + (m_given & ~m_hit).sum())

    # children, as one CSR list over both parent columns
    kids = np.concatenate([np.nonzero(father >= 0)[0], np.nonzero(mother >= 0)[0]]).astype(np.int32)
    pars = np.concatenate([father[father >= 0], mother[mother >= 0]])
    o = np.argsort(pars, kind="stable")
    ch_idx = kids[o]
    ch_ptr = np.zeros(n + 1, dtype=np.int64)
    np.add.at(ch_ptr, pars + 1, 1)
    ch_ptr = np.cumsum(ch_ptr)

    # marriages are undirected: keep both directions, drop repeats
    a = np.frombuffer(sp_src, dtype=np.int32 if sp_src.itemsize == 4 else np.int64).astype(np.int64)
    b, b_hit = to_idx(np.frombuffer(sp_nid, dtype=np.int64))
    dangling += int((~b_hit).sum())
    a, b = a[b_hit], b[b_hit].astype(np.int64)
    pairs = np.unique(np.concatenate([a * n + b, b * n + a]))
    s_src, s_dst = (pairs // n).astype(np.int64), (pairs % n).astype(np.int32)
    sp_ptr = np.zeros(n + 1, dtype=np.int64)
    np.add.at(sp_ptr, s_src + 1, 1)
    sp_ptr = np.cumsum(sp_ptr)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    np.savez(
        CACHE,
        nid=nid, order=order.astype(np.int32), father=father, mother=mother,
        gender=np.frombuffer(gender, dtype=np.int8),
        year=np.frombuffer(year, dtype=np.int16),
        dob=np.array(dob, dtype="S10"),
        ch_ptr=ch_ptr, ch_idx=ch_idx, sp_ptr=sp_ptr, sp_idx=s_dst,
        meta=np.array([dangling, os.path.getsize(CSV_PATH)], dtype=np.int64),
    )
    print(f"built {CACHE} from {n:,} rows in {time.time() - t0:.0f}s", file=sys.stderr)


class Graph:
    """The family graph as plain arrays, with row numbers as person ids."""

    def __init__(self):
        if not CACHE.exists():
            _build()
        z = np.load(CACHE)
        if int(z["meta"][1]) != os.path.getsize(CSV_PATH):
            _build()
            z = np.load(CACHE)
        self.nid = z["nid"]
        self._order = z["order"]
        self._sorted = self.nid[self._order]
        self.father = z["father"]
        self.mother = z["mother"]
        self.gender = z["gender"]          # 1 = male, 0 = female
        self.year = z["year"]
        self.dob = z["dob"]
        self.ch_ptr, self.ch_idx = z["ch_ptr"], z["ch_idx"]
        self.sp_ptr, self.sp_idx = z["sp_ptr"], z["sp_idx"]
        self.dangling = int(z["meta"][0])
        self.n = len(self.nid)

    # ---- identity ----
    def idx(self, nid):
        """Row number for an NID (str or int); -1 when it is not in the data."""
        v = int(nid)
        p = int(np.searchsorted(self._sorted, v))
        if p < self.n and self._sorted[p] == v:
            return int(self._order[p])
        return -1

    def nid_of(self, i):
        return str(int(self.nid[i]))

    def is_male(self, i):
        return bool(self.gender[i])

    def generation(self, i):
        """1 for founders (no recorded parents), else by the birth-year windows."""
        if self.father[i] < 0 and self.mother[i] < 0:
            return 1
        y = int(self.year[i])
        return 2 if y <= 1967 else 3 if y <= 1987 else 4

    # ---- one-step neighbours ----
    def father_of(self, i):
        f = int(self.father[i])
        return f if f >= 0 else None

    def mother_of(self, i):
        m = int(self.mother[i])
        return m if m >= 0 else None

    def parents(self, i):
        f, m = int(self.father[i]), int(self.mother[i])
        return [p for p in (f, m) if p >= 0]

    def children(self, i):
        return self.ch_idx[self.ch_ptr[i]:self.ch_ptr[i + 1]].tolist()

    def spouses(self, i):
        return self.sp_idx[self.sp_ptr[i]:self.sp_ptr[i + 1]].tolist()

    def neighbours(self, i):
        out = [(p, UP) for p in self.parents(i)]
        out += [(c, DOWN) for c in self.children(i)]
        out += [(s, SPOUSE) for s in self.spouses(i)]
        return out

    # ---- traversal ----
    def bfs(self, start, max_depth):
        """Shortest distance to everyone within max_depth hops (any edge type)."""
        dist = {start: 0}
        queue = deque([start])
        while queue:
            cur = queue.popleft()
            d = dist[cur]
            if d == max_depth:
                continue
            for nxt, _ in self.neighbours(cur):
                if nxt not in dist:
                    dist[nxt] = d + 1
                    queue.append(nxt)
        return dist

    def distance(self, a, b, cap=20):
        """Shortest path length between two people, or None beyond the cap."""
        if a == b:
            return 0
        da, db = {a: 0}, {b: 0}
        fa, fb = [a], [b]
        depth = 0
        while fa and fb and depth < cap:
            if len(fa) > len(fb):
                fa, fb, da, db = fb, fa, db, da
            nxt, best = [], None
            for cur in fa:
                for n2, _ in self.neighbours(cur):
                    if n2 in db:
                        cand = da[cur] + 1 + db[n2]
                        best = cand if best is None or cand < best else best
                    if n2 not in da:
                        da[n2] = da[cur] + 1
                        nxt.append(n2)
            depth += 1
            if best is not None:
                return best if best <= cap else None
            fa = nxt
        return None

    def counts(self):
        return {
            "citizens": self.n,
            "has_father": int((self.father >= 0).sum()),
            "has_mother": int((self.mother >= 0).sum()),
            "married_to": int(len(self.sp_idx) // 2),
            "founders": int(((self.father < 0) & (self.mother < 0)).sum()),
            "dangling_references": self.dangling,
        }


if __name__ == "__main__":
    t = time.time()
    g = Graph()
    print(g.counts())
    print(f"loaded in {time.time() - t:.1f}s")
