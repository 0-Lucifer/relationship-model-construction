"""
Exhaustive check of the labelling rules on small hand-built families.

The real dataset cannot contain every family shape (no woman remarries, every
parent is married, there are only four generations), so some rules can never
fire on it. This script builds one tiny family for every sequence of up to
four moves (up to father, up to mother, down to a child, across a marriage),
for every choice of genders, then asks the two labelling functions of app.py
to name the person at the end. The same oracle as the large-scale test decides
what the true relations are.

Every shortest path between the two people is tried, because the database may
return any of them.

    python experiments/micro_families.py --tag before
"""
import argparse
import itertools
import json
import sys
from collections import Counter, defaultdict, deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from oracle import Oracle, VOCABS, judge                      # noqa: E402
import app as webapp                                           # noqa: E402

MOVES = ("Uf", "Um", "D", "S")


class MicroGraph:
    """A family of a handful of people, with the same interface as Graph."""

    def __init__(self):
        self.male, self.father, self.mother = [], [], []
        self.spouse = []

    def add(self, male):
        self.male.append(bool(male))
        self.father.append(None)
        self.mother.append(None)
        self.spouse.append(set())
        return len(self.male) - 1

    def is_male(self, i):
        return self.male[i]

    def father_of(self, i):
        return self.father[i]

    def mother_of(self, i):
        return self.mother[i]

    def parents(self, i):
        return [p for p in (self.father[i], self.mother[i]) if p is not None]

    def children(self, i):
        return [c for c in range(len(self.male)) if self.father[c] == i or self.mother[c] == i]

    def spouses(self, i):
        return sorted(self.spouse[i])

    def neighbours(self, i):
        out = []
        if self.father[i] is not None:
            out.append((self.father[i], "UP", "HAS_FATHER"))
        if self.mother[i] is not None:
            out.append((self.mother[i], "UP", "HAS_MOTHER"))
        for c in self.children(i):
            out.append((c, "DOWN", "HAS_FATHER" if self.father[c] == i else "HAS_MOTHER"))
        for s in self.spouses(i):
            out.append((s, "SPOUSE", "MARRIED_TO"))
        return out

    def shortest_paths(self, a, b):
        """Every shortest path a -> b as a list of (next person, direction, type)."""
        dist = {a: 0}
        queue = deque([a])
        while queue:
            cur = queue.popleft()
            for nxt, _, _ in self.neighbours(cur):
                if nxt not in dist:
                    dist[nxt] = dist[cur] + 1
                    queue.append(nxt)
        paths = []

        def walk(cur, acc):
            if cur == b:
                paths.append(list(acc))
                return
            for nxt, direction, rtype in self.neighbours(cur):
                if dist.get(nxt) == dist[cur] + 1 and dist[nxt] <= dist[b]:
                    acc.append((cur, nxt, direction, rtype))
                    walk(nxt, acc)
                    acc.pop()

        walk(a, [])
        return paths


def build(seq, root_male, child_genders):
    """Family for one move sequence; None when the sequence cannot be built."""
    g = MicroGraph()
    cur = g.add(root_male)
    kids = iter(child_genders)
    came_down_from = None                      # the parent we arrived from, if any
    for mv in seq:
        if mv in ("Uf", "Um"):
            want_father = mv == "Uf"
            taken = g.father[cur] if want_father else g.mother[cur]
            if taken is not None:
                return None                    # that parent is the one we came from
            p = g.add(want_father)
            if want_father:
                g.father[cur] = p
            else:
                g.mother[cur] = p
            cur, came_down_from = p, None
        elif mv == "D":
            c = g.add(next(kids))
            if g.male[cur]:
                g.father[c] = cur
            else:
                g.mother[c] = cur
            came_down_from, cur = cur, c
        else:
            s = g.add(not g.male[cur])
            g.spouse[cur].add(s)
            g.spouse[s].add(cur)
            cur, came_down_from = s, None
    return g, 0, cur


def as_pair_input(g, path):
    """The path as the pair endpoint receives it from Neo4j."""
    nodes = [{"nid": str(path[0][0]), "gender": "M" if g.male[path[0][0]] else "F"}]
    rels = []
    for cur, nxt, direction, rtype in path:
        nodes.append({"nid": str(nxt), "gender": "M" if g.male[nxt] else "F"})
        if direction == "UP":
            rels.append({"type": rtype, "start": str(cur), "end": str(nxt)})
        elif direction == "DOWN":
            rels.append({"type": rtype, "start": str(nxt), "end": str(cur)})
        else:
            lo, hi = sorted((cur, nxt))
            rels.append({"type": rtype, "start": str(lo), "end": str(hi)})
    return nodes, rels


def parents_map(g, people):
    return {str(p): {"father": None if g.father[p] is None else str(g.father[p]),
                     "mother": None if g.mother[p] is None else str(g.mother[p])}
            for p in people}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-len", type=int, default=4)
    ap.add_argument("--tag", default="run")
    ap.add_argument("--vocab", choices=sorted(VOCABS), default="v3")
    args = ap.parse_args()
    VOCAB_PAIR, VOCAB_TREE = VOCABS[args.vocab]["pair"], VOCABS[args.vocab]["tree"]

    stats = {"pair": Counter(), "tree": Counter()}
    bad = {"pair": defaultdict(Counter), "tree": defaultdict(Counter)}
    families = 0
    for length in range(1, args.max_len + 1):
        for seq in itertools.product(MOVES, repeat=length):
            n_down = seq.count("D")
            for root_male in (True, False):
                for child_genders in itertools.product((True, False), repeat=n_down):
                    built = build(seq, root_male, child_genders)
                    if built is None:
                        continue
                    g, r, t = built
                    families += 1
                    rels = Oracle(g).relations(r, t)
                    pmap = parents_map(g, (r, t))
                    shape = " ".join(seq)
                    for path in g.shortest_paths(r, t):
                        nodes, edges = as_pair_input(g, path)
                        label = webapp._classify_relationship(str(r), str(t), nodes, edges, pmap)
                        v = judge(rels, g.male[t], label, VOCAB_PAIR)
                        stats["pair"][v] += 1
                        if v in ("wrong", "missed"):
                            bad["pair"][shape][f"{label} | true: {sorted(rels) or ['unrelated']}"] += 1

                        moves = [(d, rt) for _, _, d, rt in path]
                        label = webapp._label_from_path(moves, "M" if g.male[t] else "F",
                                                        pmap[str(r)], pmap[str(t)])
                        v = judge(rels, g.male[t], label, VOCAB_TREE)
                        stats["tree"][v] += 1
                        if v in ("wrong", "missed"):
                            bad["tree"][shape][f"{label} | true: {sorted(rels) or ['unrelated']}"] += 1

    out = {
        "max_len": args.max_len,
        "families": families,
        "pair": dict(stats["pair"]),
        "tree": dict(stats["tree"]),
        "pair_bad_shapes": {k: dict(v) for k, v in sorted(bad["pair"].items())},
        "tree_bad_shapes": {k: dict(v) for k, v in sorted(bad["tree"].items())},
    }
    dest = HERE / "results" / f"micro_families_{args.tag}.json"
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print("families:", families)
    for name in ("pair", "tree"):
        print(f"{name}: {dict(stats[name])}  shapes with a wrong or missed label: {len(bad[name])}")
        for shape, c in sorted(bad[name].items()):
            print(f"   [{shape}]  " + "; ".join(f"{k} x{n}" for k, n in c.most_common(2)))
    print("wrote", dest)


if __name__ == "__main__":
    main()
