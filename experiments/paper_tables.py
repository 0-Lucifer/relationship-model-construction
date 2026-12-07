"""
Print the classifier table of the paper from the result files, so the numbers
in the paper are copied by a program and not by hand.

    python experiments/paper_tables.py
"""
import json
from pathlib import Path

R = Path(__file__).resolve().parent / "results"

GROUPS = [
    ("Parent, child", ["parent", "child"]),
    ("Grandparent, grandchild", ["grandparent", "grandchild"]),
    ("Great-grandparent, great-grandchild", ["great_grandparent", "great_grandchild"]),
    ("Full sibling", ["sibling"]),
    ("Half-sibling", ["half_sibling"]),
    ("Aunt or uncle, niece or nephew", ["uncle_aunt", "nephew_niece"]),
    ("Great-aunt or -uncle, grand-niece or -nephew", ["great_uncle_aunt", "grand_nephew_niece"]),
    ("Cousin", ["cousin"]),
    ("Second cousin", ["second_cousin"]),
    ("Spouse", ["spouse"]),
    ("Co-wife", ["co_spouse"]),
    ("Step-parent, step-child", ["step_parent", "step_child"]),
    ("Parent-in-law, child-in-law", ["parent_in_law", "child_in_law"]),
    ("Sibling-in-law", ["sibling_in_law"]),
    ("Grandparent-in-law, grandchild-in-law", ["grandparent_in_law", "grandchild_in_law"]),
    ("Co-parent-in-law", ["co_parent_in_law"]),
]


def load(tag, seed=2):
    d = json.loads((R / f"classifier_{tag}_seed{seed}.json").read_text(encoding="utf-8"))
    rows = {}
    for cls, r in d["pair_endpoint"]["by_class"]["all"].items():
        rows[cls.replace("unnamed:", "")] = r
    return d, rows


def cell(rows, classes):
    """(pairs, named correctly, named wrongly, left generic) over some classes."""
    got = [rows[c] for c in classes if c in rows]
    return (sum(r["n"] for r in got), sum(r["correct"] for r in got),
            sum(r["wrong"] + r["missed"] for r in got), sum(r["no_name"] for r in got))


def main():
    before_d, before = load("before")
    after_d, after = load("after")
    named = {c for _, cs in GROUPS for c in cs}
    rest = sorted(set(before) - named)
    assert set(before) == set(after), set(before) ^ set(after)
    f = lambda n: f"{n:,}"
    total = [0] * 5
    for label, classes in GROUPS + [("No name defined (other kin, unrelated)", rest)]:
        n, bc, bw, bg = cell(before, classes)
        n2, ac, aw, ag = cell(after, classes)
        assert n == n2, (label, n, n2)
        if classes is rest:                 # here the right answer is the generic description
            bc, ac = bg, ag
        print(f"{label} & {f(n)} & {f(bc)} & {f(bw)} & {f(ac)} & {f(aw)} \\\\")
        for i, v in enumerate((n, bc, bw, ac, aw)):
            total[i] += v
    print("\\midrule")
    print("Total & " + " & ".join(f(v) for v in total) + " \\\\")
    print()
    for tag, d in (("before", before_d), ("after", after_d)):
        pe, ft = d["pair_endpoint"], d["family_tree"]
        print(tag, "calls", pe["calls"], "path mismatches", pe["path_length_mismatch_vs_csv_bfs"],
              "| summary", pe["summary"]["all"])
        print("   tree:", ft["trees"], "trees", ft["summary"]["all"], ft["membership"],
              "missing", ft["missing_by_class"], "extra", ft["extra_by_class"])
        print("   errors", pe["errors"], "| app.py", d["app_py_sha256"], d["config"])
    print("other classes:", {c: before[c]["n"] for c in rest})


if __name__ == "__main__":
    main()
