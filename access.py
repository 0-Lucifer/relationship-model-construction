"""
Access control for the Family Hierarchy Explorer.

  - Sign-in with a signed session cookie and salted password hashes.
  - Three roles. Every API route lists the roles that may call it; a route
    that is not listed is refused.
  - One masking pass over every JSON answer: a field of a citizen record is
    released only if the caller's role may read it.
  - An append-only access log. Each entry carries a keyed hash of the entry
    before it, so a removed or edited line breaks the chain.

Secrets (the Neo4j password, the cookie key, the log key) come from
environment variables or from instance/config.json, which git ignores.

    python access.py init                    # store the Neo4j password locally
    python access.py add-user NAME ROLE      # asks for a password
    python access.py list-users
    python access.py remove-user NAME
    python access.py verify-log
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INSTANCE = ROOT / "instance"
CONFIG_FILE = INSTANCE / "config.json"
USERS_FILE = INSTANCE / "users.json"
LOG_FILE = INSTANCE / "access.log"

# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------
ROLES = ("registrar", "auditor", "viewer")

CITIZEN_FIELDS = ("nid", "full_name", "gender", "dob", "brn", "blood_group",
                  "religion", "perm_address", "pres_address")

# What each role may read on a citizen record. A field that is not listed for
# a role is withheld from it.
FULL, YEAR = "full", "year"
FIELD_RULES = {
    "registrar": dict.fromkeys(CITIZEN_FIELDS, FULL),
    "auditor": {"nid": FULL, "full_name": FULL, "gender": FULL, "dob": FULL},
    "viewer": {"nid": FULL, "full_name": FULL, "gender": FULL, "dob": YEAR},
}

# Which roles may call which route (Flask endpoint names). Search is split in
# two because searching by name is how a caller could list people.
EVERYONE = frozenset(ROLES)
STAFF = frozenset({"registrar", "auditor"})
PERMISSIONS = {
    "get_stats": EVERYONE,
    "get_citizen": EVERYONE,
    "get_family_tree": EVERYONE,
    "find_relationship": EVERYONE,
    "search_citizens": EVERYONE,       # refined by SEARCH_RULES below
    "get_inheritors": STAFF,
    "birth_audit": STAFF,
}
SEARCH_RULES = {
    "name": STAFF,                     # text search over names
    "nid_prefix": STAFF,               # the first digits of an NID
    "nid_exact": EVERYONE,             # one complete 13-digit NID
}
PUBLIC = frozenset({"login", "logout", "session_info"})

# Keys the application itself adds to a citizen record: the relationship
# label of a tree node and the person it is related through. On a record,
# any other key outside CITIZEN_FIELDS is dropped.
RECORD_EXTRAS = frozenset({"_role", "_via", "_withheld"})

# (requests, seconds) per signed-in user
RATE_LIMITS = {"search": (60, 60), "record": (300, 60)}
LOGIN_FAILURES = (5, 300)              # per address and user name
IDLE_SECONDS = 30 * 60
NID_RE = re.compile(r"\d{13}")

_state = {
    "users": None,           # set by tests to replace instance/users.json
    "log_file": LOG_FILE,    # None switches the log off (experiments only)
    "rate_limits": True,
    "config": None,
}
_lock = threading.Lock()
_windows = defaultdict(deque)
_last_hash = {}


# ---------------------------------------------------------------------------
# Secrets and users
# ---------------------------------------------------------------------------
def load_config():
    """Secrets from the environment first, then instance/config.json."""
    if _state["config"]:
        return _state["config"]
    cfg = {}
    if CONFIG_FILE.exists():
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    for key, name in (("NEO4J_PASSWORD", "NEO4J_PASSWORD"),
                      ("SECRET_KEY", "BDCL_SECRET_KEY"), ("LOG_KEY", "BDCL_LOG_KEY")):
        if os.environ.get(name):
            cfg[key] = os.environ[name]
    made = False
    for key in ("SECRET_KEY", "LOG_KEY"):
        if not cfg.get(key):
            cfg[key] = secrets.token_hex(32)
            made = True
    if made:
        INSTANCE.mkdir(exist_ok=True)
        stored = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
        stored.update({k: cfg[k] for k in ("SECRET_KEY", "LOG_KEY")})
        CONFIG_FILE.write_text(json.dumps(stored, indent=2), encoding="utf-8")
    if not cfg.get("NEO4J_PASSWORD"):
        raise RuntimeError(
            "No Neo4j password. Set the NEO4J_PASSWORD environment variable "
            "or run:  python access.py init")
    _state["config"] = cfg
    return cfg


def users():
    if _state["users"] is not None:
        return _state["users"]
    if not USERS_FILE.exists():
        return {}
    return json.loads(USERS_FILE.read_text(encoding="utf-8"))


def add_user(name, role, password):
    from werkzeug.security import generate_password_hash
    name = name.strip().lower()
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if not re.fullmatch(r"[a-z0-9_.-]{2,32}", name):
        raise ValueError("user names are 2-32 letters, digits, dot, dash or underscore")
    if len(password) < 10:
        raise ValueError("passwords need at least 10 characters")
    INSTANCE.mkdir(exist_ok=True)
    everyone = users()
    everyone[name] = {"role": role, "hash": generate_password_hash(password)}
    USERS_FILE.write_text(json.dumps(everyone, indent=2), encoding="utf-8")


def configure(users=None, log_file=LOG_FILE, rate_limits=True):
    """For tests and experiments: in-memory users, another log file, no limits."""
    _state.update(users=users, log_file=log_file, rate_limits=rate_limits)
    _last_hash.clear()
    _windows.clear()


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------
def mask(value, role):
    """
    Walk a JSON answer and release only what the role may read.

    Every key named like a citizen field is checked wherever it appears. A
    dictionary that carries an 'nid' is treated as a citizen record: besides
    the field rules, keys the application does not know are dropped from it.
    """
    rules = FIELD_RULES.get(role, {})
    if isinstance(value, list):
        return [mask(v, role) for v in value]
    if not isinstance(value, dict):
        return value
    is_record = "nid" in value
    out, withheld = {}, []
    for key, item in value.items():
        if key in CITIZEN_FIELDS:
            rule = rules.get(key)
            if rule == FULL:
                out[key] = item
            elif rule == YEAR and key == "dob" and isinstance(item, str):
                year = re.search(r"\d{4}", item)
                out[key] = year.group(0) if year else None
            else:
                out[key] = None
                withheld.append(key)
        elif is_record and key not in RECORD_EXTRAS and not isinstance(item, (dict, list)):
            continue                              # unknown key on a record
        else:
            out[key] = mask(item, role)
    if withheld:
        out["_withheld"] = withheld
    return out


# ---------------------------------------------------------------------------
# Access log (hash chain)
# ---------------------------------------------------------------------------
GENESIS = "0" * 64


def _chain(key, prev, entry):
    body = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hmac.new(key, (prev + "|" + body).encode("utf-8"), hashlib.sha256).hexdigest()


def write_log(entry):
    """Append one entry. Each line holds the hash of the line before it."""
    path = _state["log_file"]
    if path is None:
        return
    key = bytes.fromhex(load_config()["LOG_KEY"])
    with _lock:
        prev = _last_hash.get(path)
        if prev is None:
            prev = GENESIS
            if Path(path).exists():
                lines = Path(path).read_text(encoding="utf-8").splitlines()
                if lines:
                    prev = json.loads(lines[-1])["hash"]
        digest = _chain(key, prev, entry)
        Path(path).parent.mkdir(exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({**entry, "prev": prev, "hash": digest}, ensure_ascii=False) + "\n")
        _last_hash[path] = digest


def verify_log(path=None):
    """Recompute the chain. Returns (intact, entries read, first bad line or None)."""
    path = Path(path or LOG_FILE)
    key = bytes.fromhex(load_config()["LOG_KEY"])
    prev, count = GENESIS, 0
    if not path.exists():
        return True, 0, None
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            row = json.loads(line)
            entry = {k: v for k, v in row.items() if k not in ("prev", "hash")}
            good = row["prev"] == prev and hmac.compare_digest(row["hash"], _chain(key, prev, entry))
        except (ValueError, KeyError):
            good = False
        if not good:
            return False, count, number
        prev, count = row["hash"], count + 1
    return True, count, None


# ---------------------------------------------------------------------------
# Flask wiring
# ---------------------------------------------------------------------------
def _allow(bucket_key, limit):
    """Sliding-window counter: at most `count` events in `seconds`."""
    count, seconds = limit
    now = time.monotonic()
    with _lock:
        window = _windows[bucket_key]
        while window and now - window[0] > seconds:
            window.popleft()
        if len(window) >= count:
            return False
        window.append(now)
        return True


def search_kind(q):
    if q.isdigit():
        return "nid_exact" if NID_RE.fullmatch(q) else "nid_prefix"
    return "name"


def describe(name, user):
    """What the page needs to know about the signed-in user."""
    role = user["role"]
    return {
        "user": name, "role": role, "fields": FIELD_RULES[role],
        "can": sorted(e for e, roles in PERMISSIONS.items() if role in roles),
        "search": sorted(k for k, roles in SEARCH_RULES.items() if role in roles),
    }


def init_app(app):
    from flask import g, jsonify, request, session
    from werkzeug.security import check_password_hash, generate_password_hash

    cfg = load_config()
    app.secret_key = cfg["SECRET_KEY"]
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=8))
    decoy = generate_password_hash(secrets.token_hex(8))

    def current():
        name = session.get("user")
        user = users().get(name) if name else None
        if not user or time.time() - session.get("seen", 0) > IDLE_SECONDS:
            session.clear()
            return None, None
        session["seen"] = time.time()
        return name, user

    def refuse(status, message):
        response = jsonify({"error": message})
        response.status_code = status
        return response

    @app.before_request
    def guard():
        if not request.path.startswith("/api/"):
            return None
        g.user, g.role = None, None
        endpoint = request.endpoint
        if endpoint in PUBLIC:
            return None
        name, user = current()
        if not user:
            return refuse(401, "Sign in to continue.")
        g.user, g.role = name, user["role"]
        if g.role not in PERMISSIONS.get(endpoint, ()):
            return refuse(403, "Your role does not allow this.")
        for value in (request.view_args or {}).values():
            if not NID_RE.fullmatch(str(value)):
                return refuse(400, "An NID is exactly 13 digits.")
        bucket = "record"
        if endpoint == "search_citizens":
            bucket = "search"
            q = request.args.get("q", "").strip()
            if len(q) >= 2 and g.role not in SEARCH_RULES[search_kind(q)]:
                return refuse(403, "Your role can only look up a complete 13-digit NID.")
        if _state["rate_limits"] and not _allow((name, bucket), RATE_LIMITS[bucket]):
            return refuse(429, "Too many requests. Wait a minute and try again.")
        return None

    @app.after_request
    def finish(response):
        if not request.path.startswith("/api/"):
            return response
        response.headers["Cache-Control"] = "no-store"
        role = g.get("role")
        if role and response.status_code == 200 and response.is_json:
            response.set_data(json.dumps(mask(response.get_json(), role), ensure_ascii=False))
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "user": g.get("user") or g.get("tried"), "role": role,
            "ip": request.remote_addr, "endpoint": request.endpoint or request.path,
            "nids": [str(v) for v in (request.view_args or {}).values()],
            "status": response.status_code,
        }
        if request.endpoint == "search_citizens":
            entry["q"] = request.args.get("q", "")[:80]
        write_log(entry)
        return response

    @app.post("/api/login")
    def login():
        body = request.get_json(silent=True) if request.is_json else None
        if not isinstance(body, dict):
            return refuse(415, "Send the user name and password as JSON.")
        name = str(body.get("username", "")).strip().lower()[:64]
        g.tried = name
        attempts = ("login", request.remote_addr, name)
        with _lock:
            window = _windows[attempts]
            while window and time.monotonic() - window[0] > LOGIN_FAILURES[1]:
                window.popleft()
            locked = len(window) >= LOGIN_FAILURES[0]
        if locked:
            return refuse(429, "Too many failed attempts. Try again in a few minutes.")
        user = users().get(name)
        # an unknown name costs the same hash check as a wrong password
        good = check_password_hash(user["hash"] if user else decoy, str(body.get("password", "")))
        if not (user and good):
            with _lock:
                _windows[attempts].append(time.monotonic())
            return refuse(401, "Wrong user name or password.")
        session.clear()
        session.permanent = True
        session["user"], session["seen"] = name, time.time()
        g.user, g.role = name, None          # logged, but the answer is not a record
        return jsonify(describe(name, user))

    @app.post("/api/logout")
    def logout():
        g.user = session.get("user")
        session.clear()
        return jsonify({"ok": True})

    @app.get("/api/session")
    def session_info():
        name, user = current()
        return jsonify(describe(name, user) if user else {"user": None})


def sign_in(client, name):
    """Tests and experiments: put a signed-in session on a Flask test client."""
    with client.session_transaction() as sess:
        sess["user"], sess["seen"] = name, time.time()


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
def _main(argv):
    import getpass
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "init":
        INSTANCE.mkdir(exist_ok=True)
        stored = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
        stored["NEO4J_PASSWORD"] = getpass.getpass("Neo4j password: ")
        CONFIG_FILE.write_text(json.dumps(stored, indent=2), encoding="utf-8")
        load_config()
        print("saved", CONFIG_FILE)
    elif cmd == "add-user" and len(argv) == 4:
        password = getpass.getpass("Password (10 characters or more): ")
        if password != getpass.getpass("Again: "):
            raise SystemExit("the two passwords differ")
        try:
            add_user(argv[2], argv[3], password)
        except ValueError as err:
            raise SystemExit(str(err))
        print(f"{argv[2].lower()} can now sign in as {argv[3]}")
    elif cmd == "list-users":
        for name, user in sorted(users().items()):
            print(f"{name:20} {user['role']}")
    elif cmd == "remove-user" and len(argv) == 3:
        everyone = users()
        if everyone.pop(argv[2].lower(), None) is None:
            raise SystemExit("no such user")
        USERS_FILE.write_text(json.dumps(everyone, indent=2), encoding="utf-8")
        print("removed", argv[2].lower())
    elif cmd == "verify-log":
        intact, count, bad = verify_log()
        print(f"{count} entries, chain intact" if intact
              else f"CHAIN BROKEN at line {bad} ({count} good entries before it)")
        raise SystemExit(0 if intact else 1)
    else:
        print(__doc__)


if __name__ == "__main__":
    _main(sys.argv)
