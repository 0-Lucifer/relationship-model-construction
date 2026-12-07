"""
Check the access rules against a table written by hand.

EXPECTED_ROUTES and EXPECTED_FIELDS below are the table printed in the paper.
They are written out here on purpose, not read from access.py, so a change to
the policy that the table does not mention fails this test.

    python experiments/test_access_matrix.py
"""
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import appclient                                   # noqa: E402
import access                                      # noqa: E402

ROKAN, HAKIM = "1949207989002", "1926209761584"    # a son and his father (synthetic)
FIELDS = ["nid", "full_name", "gender", "dob", "brn", "blood_group",
          "religion", "perm_address", "pres_address"]

EXPECTED_ROUTES = {            # route: (registrar, auditor, viewer); nobody signed in is always 401
    "stats":         (200, 200, 200),
    "citizen":       (200, 200, 200),
    "family-tree":   (200, 200, 200),
    "relationship":  (200, 200, 200),
    "search-exact":  (200, 200, 200),
    "search-prefix": (200, 200, 403),
    "search-name":   (200, 200, 403),
    "inheritors":    (200, 200, 403),
    "birth-audit":   (200, 200, 403),
}
EXPECTED_FIELDS = {            # field: what each role receives
    "nid":          ("full", "full", "full"),
    "full_name":    ("full", "full", "full"),
    "gender":       ("full", "full", "full"),
    "dob":          ("full", "full", "year"),
    "brn":          ("full", None, None),
    "blood_group":  ("full", None, None),
    "religion":     ("full", None, None),
    "perm_address": ("full", None, None),
    "pres_address": ("full", None, None),
}
ROLES = ("registrar", "auditor", "viewer")


def records(value):
    """Every citizen record anywhere in a JSON answer."""
    if isinstance(value, dict):
        if "nid" in value:
            yield value
        for item in value.values():
            yield from records(item)
    elif isinstance(value, list):
        for item in value:
            yield from records(item)


def main():
    log = Path(tempfile.mkdtemp()) / "access_test.log"
    webapp = appclient.prepare(log_file=log, rate_limits=False)
    failures, checks = [], 0

    def expect(what, got, want):
        nonlocal checks
        checks += 1
        if got != want:
            failures.append(f"{what}: got {got!r}, expected {want!r}")

    full = appclient.client("registrar")
    tree = full.get(f"/api/family-tree/{ROKAN}").get_json()
    mother = next(n for n in tree["nodes"].values() if n.get("_role") == "Mother")["nid"]
    truth = {r["nid"]: r for r in records(tree)}
    urls = {
        "stats": "/api/stats", "citizen": f"/api/citizen/{ROKAN}",
        "family-tree": f"/api/family-tree/{ROKAN}",
        "relationship": f"/api/relationship/{ROKAN}/{HAKIM}",
        "search-exact": f"/api/search?q={ROKAN}", "search-prefix": "/api/search?q=19492079",
        "search-name": "/api/search?q=Rokan Sarker",
        "inheritors": f"/api/inheritors/{HAKIM}", "birth-audit": f"/api/birth-audit/{HAKIM}/{mother}",
    }

    # 1. routes: who may call what
    anonymous = webapp.app.test_client()
    for route, url in urls.items():
        expect(f"anonymous {route}", anonymous.get(url).status_code, 401)
    seen_records = 0
    for i, role in enumerate(ROLES):
        client = appclient.client(role)
        for route, url in urls.items():
            response = client.get(url)
            expect(f"{role} {route}", response.status_code, EXPECTED_ROUTES[route][i])
            expect(f"{role} {route} cache header", response.headers.get("Cache-Control"), "no-store")
            if response.status_code != 200:
                continue
            # 2. fields: on every record in every answer
            text = response.get_data(as_text=True)
            for record in records(response.get_json()):
                seen_records += 1
                real = truth.get(record["nid"])
                for field in FIELDS:
                    if field not in record:
                        continue
                    rule = EXPECTED_FIELDS[field][i]
                    want = (real[field] if rule == "full" else real[field][:4] if rule == "year" else None) \
                        if real else None
                    if real:
                        expect(f"{role} {route} {field}", record[field], want)
                    elif rule is None:
                        expect(f"{role} {route} {field}", record[field], None)
            # 3. nothing withheld may appear anywhere in the raw answer
            if role != "registrar":
                me = truth[ROKAN]
                for field in ("brn", "blood_group", "perm_address"):
                    if EXPECTED_FIELDS[field][i] is None and len(str(me[field])) > 3:
                        expect(f"{role} {route} leaks {field}", str(me[field]) in text, False)
                if EXPECTED_FIELDS["dob"][i] == "year":
                    expect(f"{role} {route} leaks full dob", me["dob"] in text, False)

    # 4. refused by default, and input checks
    expect("unlisted route", full.get("/api/export-everything").status_code, 403)
    for bad in ("123", "19492079890021", "1949207989x02", "1949207989002'%20OR%201=1"):
        expect(f"bad NID {bad}", full.get(f"/api/citizen/{bad}").status_code, 400)

    # 5. sign-in: real hashes, wrong password, lock-out, cookie flags
    from werkzeug.security import generate_password_hash
    access.configure(users={"clerk": {"role": "viewer", "hash": generate_password_hash("correct horse 42")}},
                     log_file=log, rate_limits=True)
    browser = webapp.app.test_client()
    expect("form-encoded login refused",
           browser.post("/api/login", data={"username": "clerk", "password": "x"}).status_code, 415)
    expect("wrong password", browser.post("/api/login", json={"username": "clerk", "password": "nope"}).status_code, 401)
    expect("unknown user", browser.post("/api/login", json={"username": "ghost", "password": "nope"}).status_code, 401)
    good = browser.post("/api/login", json={"username": "clerk", "password": "correct horse 42"})
    expect("right password", good.status_code, 200)
    cookie = good.headers.get("Set-Cookie", "")
    expect("cookie HttpOnly", "HttpOnly" in cookie, True)
    expect("cookie SameSite", "SameSite=Lax" in cookie, True)
    expect("signed-in viewer", browser.get(f"/api/citizen/{ROKAN}").status_code, 200)
    with browser.session_transaction() as sess:
        sess["seen"] = time.time() - access.IDLE_SECONDS - 5
    expect("idle session ends", browser.get(f"/api/citizen/{ROKAN}").status_code, 401)
    browser.post("/api/login", json={"username": "clerk", "password": "correct horse 42"})
    browser.post("/api/logout")
    expect("after sign-out", browser.get(f"/api/citizen/{ROKAN}").status_code, 401)
    for _ in range(access.LOGIN_FAILURES[0]):
        browser.post("/api/login", json={"username": "clerk", "password": "guess"})
    expect("locked after repeated failures",
           browser.post("/api/login", json={"username": "clerk", "password": "correct horse 42"}).status_code, 429)

    # 6. rate limit on search
    access.configure(users=appclient.USERS, log_file=log, rate_limits=True)
    fast = appclient.client("auditor")
    codes = [fast.get(f"/api/search?q={ROKAN}").status_code for _ in range(access.RATE_LIMITS["search"][0] + 1)]
    expect("search within the limit", set(codes[:-1]), {200})
    expect("search over the limit", codes[-1], 429)

    # 7. the log: every call is there, and the chain notices tampering
    lines = log.read_text(encoding="utf-8").splitlines()
    statuses = [json.loads(line)["status"] for line in lines]
    expect("denials are logged", all(code in statuses for code in (400, 401, 403, 415, 429)), True)
    expect("chain intact", access.verify_log(log)[0], True)
    edited = lines[:]
    row = json.loads(edited[40]); row["user"] = "someone-else"; edited[40] = json.dumps(row)
    log.write_text("\n".join(edited) + "\n", encoding="utf-8")
    expect("edited line detected", access.verify_log(log)[::2], (False, 41))
    log.write_text("\n".join(lines[:40] + lines[41:]) + "\n", encoding="utf-8")
    expect("removed line detected", access.verify_log(log)[::2], (False, 41))
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 8. cost per request: time spent in the guard, the masking pass and the log
    access.configure(users=appclient.USERS, log_file=log, rate_limits=True)
    spent = []
    hooks = webapp.app.before_request_funcs[None], webapp.app.after_request_funcs[None]

    def timed(fn):
        def wrapper(*args, **kwargs):
            t = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                spent[-1] += time.perf_counter() - t
        return wrapper
    originals = [list(h) for h in hooks]
    for h in hooks:
        h[:] = [timed(fn) for fn in h]
    cost = {}
    nids = [n for n in truth][:40]
    for route in ("citizen", "family-tree"):
        for role in ("registrar", "viewer"):
            client, total, inside = appclient.client(role), [], []
            for nid in nids:
                spent.append(0.0)
                t = time.perf_counter()
                client.get(f"/api/{route}/{nid}")
                total.append((time.perf_counter() - t) * 1000)
                inside.append(spent[-1] * 1000)
            cost[f"{route}/{role}"] = {"request_ms": round(statistics.median(total), 3),
                                       "access_control_ms": round(statistics.median(inside), 3)}
    for h, original in zip(hooks, originals):
        h[:] = original

    out = {"checks": checks, "failures": failures, "records_checked": seen_records,
           "routes": EXPECTED_ROUTES, "fields": EXPECTED_FIELDS, "roles": ROLES,
           "log_entries": len(lines), "cost_per_request": cost}
    (HERE / "results" / "access_matrix.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"{checks} checks, {len(failures)} failures, {seen_records} records inspected, {len(lines)} log entries")
    for f in failures[:20]:
        print("  FAIL", f)
    print(json.dumps(cost, indent=1))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
