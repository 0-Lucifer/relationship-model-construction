"""
Build test households for the birth-registration audit.

The synthetic dataset cannot test the audit: every child there is born on
15 June, so two siblings are either twins or at least a year apart, and the
270-day rule can never fire. This script builds households with day-level
birth dates from a simple model of births and of registration mistakes. The
270-day rule is not used anywhere in here.

Two files are written:

  results/audit_cases.json   the records to load (no labels)
  ~/bdcl-data/audit_key.json the answer key (outside the repository)

eval_audit.py loads the first, runs the audit, saves what it flagged, and only
then opens the key.

    python experiments/plant_anomalies.py --seed 7
"""
import argparse
import json
import random
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
from graph_store import DATA_DIR                      # noqa: E402

PREFIX = "9999"            # no real NID starts with this (real ones start with a birth year)

# How many households of each kind. Kinds starting with "ok_" hold no error.
PLAN = [
    ("ok_ordinary",        900),   # births spaced by the model, nothing special
    ("ok_twins",           120),   # one twin pair, both registered on the birth day
    ("ok_twins_midnight",   20),   # twins born either side of midnight (1 day apart)
    ("ok_short_interval",  100),   # early conception and a preterm birth
    ("ok_gap_269",          20),   # two real births exactly 269 days apart
    ("ok_gap_270",          20),
    ("ok_gap_271",          20),
    ("ok_mixed_format",     60),   # one date stored as DD/MM/YYYY, no error
    ("dup_same_day",       150),   # one child registered twice, same date
    ("dup_near",           150),   # second registration 1-30 days off
    ("dup_mid",            100),   # second registration 31-269 days off
    ("dup_day_month_swap", 100),   # second registration with day and month swapped
    ("dup_year_shift",     100),   # second registration 1-3 years off
    ("dup_no_mother",      100),   # second registration 1-30 days off, mother left blank
    ("ghost_child",        100),   # a child who was never born, date made up
    ("wrong_date",         100),   # one real child, date mistyped
]

MALE = ["Rahim", "Karim", "Jamal", "Kamal", "Hasan", "Rafiq", "Salim", "Nasir", "Tareq", "Imran"]
FEMALE = ["Rahima", "Karima", "Jamila", "Salma", "Hasina", "Rokeya", "Nasima", "Taslima", "Ayesha", "Farida"]
FAMILY = ["Uddin", "Hossain", "Ahmed", "Sarker", "Mia", "Khan", "Akter", "Islam", "Molla", "Sheikh"]


def gestation(rng, preterm=None):
    """Length of a pregnancy in days. About one birth in eight is preterm."""
    if preterm is None:
        preterm = rng.random() < 0.12
    if preterm:
        return rng.randint(196, 258)                   # 28 to 36 completed weeks
    return max(259, min(294, round(rng.gauss(280, 9))))


def wait_to_conceive(rng):
    """Days from one delivery to the next conception: median about 20 months."""
    return max(45, round(rng.lognormvariate(6.4, 0.6)))


def births(rng, n):
    """Birth dates of n children of one mother, from the model above."""
    first = date(rng.randint(1975, 2012), 1, 1) + timedelta(days=rng.randint(0, 364))
    out = [first]
    for _ in range(n - 1):
        out.append(out[-1] + timedelta(days=wait_to_conceive(rng) + gestation(rng)))
    return out


class Builder:
    def __init__(self, rng):
        self.rng = rng
        self.serial = 0
        self.records = []
        self.key = []

    def nid(self):
        self.serial += 1
        return f"{PREFIX}{self.serial:09d}"

    def person(self, name, gender, dob, father=None, mother=None):
        n = self.nid()
        self.records.append({
            "nid": n, "brn": "9999" + n, "full_name": name, "gender": gender,
            "blood_group": "O+", "dob": dob if isinstance(dob, str) else dob.isoformat(),
            "religion": "Muslim", "perm_address": "Audit test household",
            "pres_address": "Audit test household", "father_nid": father, "mother_nid": mother,
        })
        return n

    def child(self, family, dob, father, mother, name=None, gender=None):
        gender = gender or self.rng.choice("MF")
        name = name or f"{self.rng.choice(MALE if gender == 'M' else FEMALE)} {family}"
        return self.person(name, gender, dob, father, mother), name, gender

    def household(self, kind):
        rng = self.rng
        family = rng.choice(FAMILY)
        father = self.person(f"{rng.choice(MALE)} {family}", "M", date(1950, 1, 1))
        mother = self.person(f"{rng.choice(FEMALE)} {family}", "F", date(1955, 1, 1))
        dates = births(rng, rng.randint(2, 5))
        planted = []           # NIDs of records that should not be there or are wrong
        note = {}

        if kind == "ok_twins":
            i = rng.randrange(len(dates))
            dates.insert(i, dates[i])
        elif kind == "ok_twins_midnight":
            i = rng.randrange(len(dates))
            dates.insert(i + 1, dates[i] + timedelta(days=1))
        elif kind == "ok_short_interval":
            # conception three to eight weeks after a delivery, then a preterm birth
            i = rng.randrange(len(dates))
            gap = rng.randint(21, 56) + gestation(rng, preterm=True)
            dates = dates[:i + 1] + [dates[i] + timedelta(days=gap)]
            note["true_gap_days"] = gap
        elif kind.startswith("ok_gap_"):
            gap = int(kind.rsplit("_", 1)[1])
            dates = dates[:1] + [dates[0] + timedelta(days=gap)]
            note["true_gap_days"] = gap
        elif kind == "dup_day_month_swap":
            # the model must give a child whose day and month can be swapped
            while not any(d.day <= 12 and d.day != d.month for d in dates):
                dates = births(rng, rng.randint(2, 5))

        kids = [self.child(family, d, father, mother) for d in dates]

        def pick(ok=lambda d: True):
            return rng.choice([i for i, d in enumerate(dates) if ok(d)])

        def duplicate(i, new_dob, with_mother=True):
            _, name, gender = kids[i]
            first, last = name.split(" ", 1)
            spelled = first if rng.random() < 0.5 else first.replace("a", "o", 1)
            n, _, _ = self.child(family, new_dob, father, mother if with_mother else None,
                                 name=f"{spelled} {last}", gender=gender)
            planted.append(n)
            note["original"] = kids[i][0]
            note["shift_days"] = (new_dob - dates[i]).days if not isinstance(new_dob, str) else None

        if kind == "ok_mixed_format":
            i = pick()
            rec = next(r for r in self.records if r["nid"] == kids[i][0])
            rec["dob"] = dates[i].strftime("%d/%m/%Y")
            note["reformatted"] = kids[i][0]
        elif kind == "dup_same_day":
            i = pick()
            duplicate(i, dates[i])
        elif kind in ("dup_near", "dup_no_mother"):
            i = pick()
            duplicate(i, dates[i] + timedelta(days=rng.choice((-1, 1)) * rng.randint(1, 30)),
                      with_mother=(kind == "dup_near"))
        elif kind == "dup_mid":
            i = pick()
            duplicate(i, dates[i] + timedelta(days=rng.choice((-1, 1)) * rng.randint(31, 269)))
        elif kind == "dup_day_month_swap":
            i = pick(lambda d: d.day <= 12 and d.day != d.month)
            duplicate(i, dates[i].replace(day=dates[i].month, month=dates[i].day))
        elif kind == "dup_year_shift":
            i = pick(lambda d: not (d.month == 2 and d.day == 29))
            duplicate(i, dates[i].replace(year=dates[i].year + rng.choice((-3, -2, -1, 1, 2, 3))))
        elif kind == "ghost_child":
            # the person inventing the record picks a date somewhere in the family's span
            lo, hi = dates[0] - timedelta(days=730), dates[-1] + timedelta(days=730)
            made_up = lo + timedelta(days=rng.randint(0, (hi - lo).days))
            n, _, _ = self.child(family, made_up, father, mother)
            planted.append(n)
        elif kind == "wrong_date":
            # a real child whose date was typed wrong: one digit of the month or year
            i = pick(lambda d: d.day <= 28)
            d = dates[i]
            if rng.random() < 0.5:
                wrong = d.replace(month=rng.choice([m for m in range(1, 13) if m != d.month]))
            else:
                wrong = d.replace(year=d.year + rng.choice((-2, -1, 1, 2)))
            rec = next(r for r in self.records if r["nid"] == kids[i][0])
            rec["dob"] = wrong.isoformat()
            planted.append(kids[i][0])
            note["true_dob"] = d.isoformat()

        self.key.append({"father": father, "mother": mother, "kind": kind,
                         "planted": planted, **note})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    order = [kind for kind, count in PLAN for _ in range(count)]
    rng.shuffle(order)                       # kinds are not recoverable from NID order
    b = Builder(rng)
    for kind in order:
        b.household(kind)

    cases = {"seed": args.seed, "prefix": PREFIX,
             "couples": [[k["father"], k["mother"]] for k in b.key],
             "records": b.records}
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "audit_cases.json").write_text(json.dumps(cases), encoding="utf-8")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "audit_key.json").write_text(
        json.dumps({"seed": args.seed, "plan": PLAN, "households": b.key}), encoding="utf-8")
    print(f"{len(b.key)} households, {len(b.records)} records, seed {args.seed}")


if __name__ == "__main__":
    main()
