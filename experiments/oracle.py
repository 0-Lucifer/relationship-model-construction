"""
Independent ground truth for kinship labels.

The system under test (app.py) names a relationship by walking a path and
counting its up, down and marriage moves. This oracle never looks at a path.
It works from the definitions instead:

  * blood relations come from common ancestors. Two people are related at
    (i, j) when some ancestor sits i generations above the first person and
    j above the second, reached along two lines that share nobody else;
  * relations by marriage come from set membership (spouses of a parent,
    parents of a spouse, and so on).

Two people can be related in more than one way (the data contains cousin
marriages), so the answer is a set. A label is right when the relation it
names is in that set and its gender matches the person it describes.

It runs on anything that offers parents(), children(), spouses(), father_of(),
mother_of(), is_male() and neighbours(): the 5.13M-person graph in
graph_store.py, or a hand-built family in micro_families.py.
"""
import re

MAX_UP = 4          # the data has four generations; nobody has a deeper ancestor

# canonical path length of each relation, used only to pick the closest one
# when a pair is related in several ways
DISTANCE = {
    "spouse": 1, "parent": 1, "child": 1,
    "sibling": 2, "half_sibling": 2, "grandparent": 2, "grandchild": 2,
    "co_spouse": 2, "step_parent": 2, "step_child": 2,
    "parent_in_law": 2, "child_in_law": 2,
    "uncle_aunt": 3, "nephew_niece": 3, "great_grandparent": 3,
    "great_grandchild": 3, "sibling_in_law": 3, "grandparent_in_law": 3,
    "co_parent_in_law": 3, "step_sibling": 3, "step_grandparent": 3,
    "step_grandchild": 3, "grandchild_in_law": 3,
    "cousin": 4, "great_uncle_aunt": 4, "grand_nephew_niece": 4,
    "uncle_aunt_by_marriage": 4, "nephew_niece_by_marriage": 4,
    "cousin_once_removed": 5, "second_cousin": 6,
}

# Relations the system has a name for. "v1" is the code as first measured
# (count-based rules); "v2" is the code after the order-sensitive fix, which
# also names three more shapes; "v3" adds the two reverse directions that v2
# left without a name (grand-nephew or -niece, grandchild-in-law).
_V1_PAIR = {
    "spouse", "parent", "child", "sibling", "half_sibling", "grandparent",
    "grandchild", "co_spouse", "step_parent", "step_child", "parent_in_law",
    "child_in_law", "uncle_aunt", "nephew_niece", "great_grandparent",
    "great_grandchild", "sibling_in_law", "cousin", "great_uncle_aunt",
    "second_cousin",
}
_V2 = _V1_PAIR | {"grandparent_in_law", "co_parent_in_law", "step_sibling"}
_V3 = _V2 | {"grand_nephew_niece", "grandchild_in_law"}
VOCABS = {
    "v1": {"pair": _V1_PAIR, "tree": _V1_PAIR | {"grandparent_in_law"}},
    "v2": {"pair": _V2, "tree": _V2},
    "v3": {"pair": _V3, "tree": _V3},
}
VOCAB_PAIR, VOCAB_TREE = VOCABS["v3"]["pair"], VOCABS["v3"]["tree"]

# relations the family tree is designed to show (graph or table); everything
# else, in-laws above all, is left out on purpose
TREE_MEMBERS = {
    "spouse", "parent", "child", "sibling", "half_sibling", "grandparent",
    "grandchild", "great_grandparent", "great_grandchild", "co_spouse",
    "step_parent", "uncle_aunt", "nephew_niece", "cousin",
}

DIRECT_UP = {1: "parent", 2: "grandparent", 3: "great_grandparent"}
DIRECT_DOWN = {1: "child", 2: "grandchild", 3: "great_grandchild"}
COLLATERAL = {
    (2, 1): "uncle_aunt", (1, 2): "nephew_niece", (2, 2): "cousin",
    (3, 1): "great_uncle_aunt", (1, 3): "grand_nephew_niece",
    (3, 2): "cousin_once_removed", (2, 3): "cousin_once_removed",
    (3, 3): "second_cousin",
}


class Oracle:
    def __init__(self, graph):
        self.g = graph

    # ---- building blocks ----
    def up_paths(self, person, max_up=MAX_UP):
        """Every line of ascent from a person: (person,), (person, parent), ..."""
        out, frontier = [(person,)], [(person,)]
        for _ in range(max_up):
            nxt = []
            for path in frontier:
                for p in self.g.parents(path[-1]):
                    if p not in path:
                        nxt.append(path + (p,))
            out.extend(nxt)
            frontier = nxt
        return out

    def siblings(self, person):
        """Everyone who shares at least one parent (full or half)."""
        out = set()
        for p in self.g.parents(person):
            out.update(self.g.children(p))
        out.discard(person)
        return out

    def _sibling_kind(self, x, y):
        """'full', 'half', or 'unknown' when a parent is missing from the record."""
        fx, fy = self.g.father_of(x), self.g.father_of(y)
        mx, my = self.g.mother_of(x), self.g.mother_of(y)
        if None in (fx, fy, mx, my):
            return "unknown"          # a missing parent is not a different parent
        return "full" if (fx == fy and mx == my) else "half"

    # ---- blood ----
    def blood(self, r, t):
        """Set of (i, j, kind): kind is 'direct', 'full', 'half' or 'unknown'."""
        found = set()
        by_top = {}
        for pt in self.up_paths(t):
            by_top.setdefault(pt[-1], []).append(pt)
        for pr in self.up_paths(r):
            for pt in by_top.get(pr[-1], ()):
                i, j = len(pr) - 1, len(pt) - 1
                if i == 0 and j == 0:
                    continue
                if set(pr[:-1]) & set(pt[:-1]):
                    continue                      # the two lines share someone else
                if i == 0 or j == 0:
                    found.add((i, j, "direct"))
                else:
                    found.add((i, j, self._sibling_kind(pr[-2], pt[-2])))
        return found

    # ---- everything, as names ----
    def relations(self, r, t):
        """All true relations of t to r ("t is r's ...")."""
        g = self.g
        if r == t:
            return {"self"}
        rel = set()

        for i, j, kind in self.blood(r, t):
            if j == 0:                             # t is above r
                rel.add(DIRECT_UP.get(i, f"ancestor_{i}"))
            elif i == 0:                           # t is below r
                rel.add(DIRECT_DOWN.get(j, f"descendant_{j}"))
            elif (i, j) == (1, 1):
                rel.add("half_sibling" if kind == "half" else "sibling")
            else:
                rel.add(COLLATERAL.get((i, j), f"collateral_{i}_{j}"))

        sp_r, sp_t = set(g.spouses(r)), set(g.spouses(t))
        par_r, par_t = set(g.parents(r)), set(g.parents(t))
        ch_r = set(g.children(r))
        sib_r = self.siblings(r)

        if t in sp_r:
            rel.add("spouse")
        elif sp_r & sp_t:
            rel.add("co_spouse")

        # married to my parent, but not my parent
        if t not in par_r and any(t in g.spouses(p) for p in par_r):
            rel.add("step_parent")
        # my spouse's child, but not mine
        if t not in ch_r and par_t & sp_r:
            rel.add("step_child")
        # my spouse's parent
        if any(t in g.parents(s) for s in sp_r):
            rel.add("parent_in_law")
        # my child's spouse
        if sp_t & ch_r:
            rel.add("child_in_law")
        # my spouse's sibling, or my sibling's spouse
        if any(t in self.siblings(s) for s in sp_r) or (sp_t & sib_r):
            rel.add("sibling_in_law")

        # relations the system has no name for; kept so an honest "no name"
        # can be told apart from a missed one
        if any(t in g.parents(p) for s in sp_r for p in g.parents(s)):
            rel.add("grandparent_in_law")
        if any(t in g.parents(s) for c in ch_r for s in g.spouses(c)) and t not in sp_r:
            rel.add("co_parent_in_law")
        if any(sp_t & set(g.children(c)) for c in ch_r):
            rel.add("grandchild_in_law")
        step_parents = {s for p in par_r for s in g.spouses(p)} - par_r
        if t not in sib_r and par_t & step_parents and not (par_t & par_r):
            rel.add("step_sibling")
        if (any(t in g.spouses(gp) for p in par_r for gp in g.parents(p))
                or any(t in g.parents(sp) for sp in step_parents)) \
                and not any(t in g.parents(p) for p in par_r):
            rel.add("step_grandparent")
        if any(par_t & set(g.children(s)) for s in sp_r) \
                and not any(par_t & {c} for c in ch_r):
            rel.add("step_grandchild")
        uncles = {u for p in par_r for u in self.siblings(p)}
        if sp_t & uncles and t not in par_r:
            rel.add("uncle_aunt_by_marriage")
        nephews = {c for s in sib_r for c in g.children(s)}
        sp_nephews = {c for s in sp_r for b in self.siblings(s) for c in g.children(b)}
        if (sp_t & nephews) or (t in sp_nephews and t not in nephews and t not in ch_r):
            rel.add("nephew_niece_by_marriage")
        return rel

    @staticmethod
    def primary(rels, vocab):
        """The closest relation the system could name; else the closest unnamed one."""
        named = sorted((DISTANCE.get(k, 9), k) for k in rels if k in vocab)
        if named:
            return named[0][1]
        other = sorted((DISTANCE.get(k, 9), k) for k in rels)
        return "unnamed:" + other[0][1] if other else "unrelated"

    # ---- who to test ----
    def candidates(self, r, max_hops=4):
        """Everyone within max_hops of r, plus all blood kin to second cousins."""
        g = self.g
        out = set(g.bfs(r, max_hops))
        tops = {path[-1] for path in self.up_paths(r, 3)}
        for top in tops:
            frontier = [top]
            for _ in range(3):
                frontier = [c for p in frontier for c in g.children(p)]
                out.update(frontier)
        out.discard(r)
        return out


# ---------------------------------------------------------------------------
# reading the system's labels
# ---------------------------------------------------------------------------
_LABELS = {
    "Father": ("parent", "M"), "Mother": ("parent", "F"),
    "Son": ("child", "M"), "Daughter": ("child", "F"),
    "Husband": ("spouse", "M"), "Wife": ("spouse", "F"),
    "Spouse (Husband)": ("spouse", "M"), "Spouse (Wife)": ("spouse", "F"),
    "Grandfather": ("grandparent", "M"), "Grandmother": ("grandparent", "F"),
    "Grandson": ("grandchild", "M"), "Granddaughter": ("grandchild", "F"),
    "Great-Grandfather": ("great_grandparent", "M"),
    "Great-Grandmother": ("great_grandparent", "F"),
    "Great-Grandson": ("great_grandchild", "M"),
    "Great-Granddaughter": ("great_grandchild", "F"),
    "Brother": ("sibling", "M"), "Sister": ("sibling", "F"),
    "Half-Brother": ("half_sibling", "M"), "Half-Sister": ("half_sibling", "F"),
    "Uncle": ("uncle_aunt", "M"), "Aunt": ("uncle_aunt", "F"),
    "Nephew": ("nephew_niece", "M"), "Niece": ("nephew_niece", "F"),
    "Cousin": ("cousin", None), "Second Cousin": ("second_cousin", None),
    "Great-Uncle": ("great_uncle_aunt", "M"), "Great-Aunt": ("great_uncle_aunt", "F"),
    "Grand-Nephew": ("grand_nephew_niece", "M"), "Grand-Niece": ("grand_nephew_niece", "F"),
    "Grandson-in-law": ("grandchild_in_law", "M"),
    "Granddaughter-in-law": ("grandchild_in_law", "F"),
    "Father-in-law": ("parent_in_law", "M"), "Mother-in-law": ("parent_in_law", "F"),
    "Son-in-law": ("child_in_law", "M"), "Daughter-in-law": ("child_in_law", "F"),
    "Brother-in-law": ("sibling_in_law", "M"), "Sister-in-law": ("sibling_in_law", "F"),
    "Grandfather-in-law": ("grandparent_in_law", "M"),
    "Grandmother-in-law": ("grandparent_in_law", "F"),
    "Co-Wife": ("co_spouse", "F"), "Co-Husband": ("co_spouse", "M"),
    "Step-Father": ("step_parent", "M"), "Step-Mother": ("step_parent", "F"),
    "Step-Son": ("step_child", "M"), "Step-Daughter": ("step_child", "F"),
    "Step-Brother": ("step_sibling", "M"), "Step-Sister": ("step_sibling", "F"),
    "Co-Father-in-law": ("co_parent_in_law", "M"),
    "Co-Mother-in-law": ("co_parent_in_law", "F"),
    "Self": ("self", None), "Same person": ("self", None),
}
_GREAT = re.compile(r"^((?:Great-)+)(Grandfather|Grandmother|Grandson|Granddaughter)$")


def parse_label(label):
    """System label -> (relation, gender or None). None relation means 'no name'."""
    if label in _LABELS:
        return _LABELS[label]
    if label == "Related" or label.startswith("Related ("):
        return (None, None)
    m = _GREAT.match(label)
    if m:
        depth = m.group(1).count("Great-") + 2
        up = m.group(2) in ("Grandfather", "Grandmother")
        male = m.group(2) in ("Grandfather", "Grandson")
        return (f"{'ancestor' if up else 'descendant'}_{depth}", "M" if male else "F")
    raise ValueError(f"label the oracle does not know: {label!r}")


def judge(rels, target_is_male, label, vocab):
    """
    'correct'  the label names a true relation, with the right gender
    'wrong'    the label names something that is not true
    'missed'   the system gave no name although it has one for a true relation
    'no_name'  the system gave no name and has none for this pair (right to abstain)
    """
    key, gender = parse_label(label)
    if key is None:
        return "missed" if rels & vocab else "no_name"
    if key not in rels:
        return "wrong"
    if gender is not None and (gender == "M") != bool(target_is_male):
        return "wrong"
    return "correct"
