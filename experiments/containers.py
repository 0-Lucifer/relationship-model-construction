"""
Start and stop the two benchmark databases in Docker.

Both engines run in containers with the same memory cap, so neither has the
advantage of running natively. They are meant to run one at a time. Data lives
in named Docker volumes, never in the repository.

    python experiments/containers.py up pg        # or: neo4j
    python experiments/containers.py down pg
    python experiments/containers.py status

Passwords are generated on first use and kept in experiments/.env, which git
ignores.
"""
import secrets
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV = HERE / ".env"
MEMORY = "5g"

PG = {"name": "bdcl-pg", "image": "postgres:17", "volume": "bdcl-pgdata", "port": 55432}
NEO = {"name": "bdcl-neo4j", "image": "neo4j:2026.06.0", "volume": "bdcl-neo4jdata",
       "bolt": 57687, "http": 57474}

# Settings that are reported in the paper. Both engines get roughly 4.5 GB.
PG_SETTINGS = {
    "shared_buffers": "2GB",
    "effective_cache_size": "4GB",
    "work_mem": "64MB",
    "maintenance_work_mem": "1GB",
    "max_wal_size": "8GB",
    "random_page_cost": "1.1",
}
NEO_SETTINGS = {
    "NEO4J_server_memory_heap_initial__size": "1500m",
    "NEO4J_server_memory_heap_max__size": "1500m",
    "NEO4J_server_memory_pagecache_size": "3g",
}


def env():
    """Read experiments/.env, creating the passwords the first time."""
    values = {}
    if ENV.exists():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip()
    changed = False
    for key in ("BENCH_PG_PASSWORD", "BENCH_NEO4J_PASSWORD"):
        if key not in values:
            values[key] = secrets.token_urlsafe(18)
            changed = True
    if changed:
        ENV.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return values


def sh(*args, check=True):
    done = subprocess.run(args, capture_output=True, text=True)
    if check and done.returncode != 0:
        # the command line can hold a password, so only the tool's message is shown
        raise SystemExit(f"{args[0]} {args[1]} failed: {done.stderr.strip()[-400:]}")
    return done


def exists(name):
    return bool(sh("docker", "ps", "-a", "-q", "-f", f"name=^{name}$").stdout.strip())


def running(name):
    return bool(sh("docker", "ps", "-q", "-f", f"name=^{name}$").stdout.strip())


def up(which):
    e = env()
    if which == "pg":
        c = PG
        if not exists(c["name"]):
            cmd = ["docker", "run", "-d", "--name", c["name"], "--memory", MEMORY,
                   "--shm-size", "1g", "-p", f"127.0.0.1:{c['port']}:5432",
                   "-e", f"POSTGRES_PASSWORD={e['BENCH_PG_PASSWORD']}",
                   "-e", "POSTGRES_DB=bdcl",
                   "-v", f"{c['volume']}:/var/lib/postgresql/data", c["image"]]
            for k, v in PG_SETTINGS.items():
                cmd += ["-c", f"{k}={v}"]
            sh(*cmd)
        elif not running(c["name"]):
            sh("docker", "start", c["name"])
        for _ in range(60):
            if sh("docker", "exec", c["name"], "pg_isready", "-U", "postgres", "-d", "bdcl",
                  check=False).returncode == 0:
                break
            time.sleep(1)
        else:
            raise SystemExit("PostgreSQL did not become ready")
    else:
        c = NEO
        if not exists(c["name"]):
            cmd = ["docker", "run", "-d", "--name", c["name"], "--memory", MEMORY,
                   "-p", f"127.0.0.1:{c['bolt']}:7687", "-p", f"127.0.0.1:{c['http']}:7474",
                   "-e", f"NEO4J_AUTH=neo4j/{e['BENCH_NEO4J_PASSWORD']}",
                   "-v", f"{c['volume']}:/data"]
            for k, v in NEO_SETTINGS.items():
                cmd += ["-e", f"{k}={v}"]
            sh(*cmd, c["image"])
        elif not running(c["name"]):
            sh("docker", "start", c["name"])
        from neo4j import GraphDatabase
        for _ in range(120):
            try:
                d = GraphDatabase.driver(f"bolt://127.0.0.1:{c['bolt']}",
                                         auth=("neo4j", e["BENCH_NEO4J_PASSWORD"]))
                d.verify_connectivity()
                d.close()
                break
            except Exception:
                time.sleep(1)
        else:
            raise SystemExit("Neo4j did not become ready")
    print(f"{c['name']} is up")


def down(which):
    c = PG if which == "pg" else NEO
    if running(c["name"]):
        sh("docker", "stop", "-t", "60", c["name"])
    print(f"{c['name']} is stopped (data kept in volume {c['volume']})")


def status():
    for c in (PG, NEO):
        state = "running" if running(c["name"]) else "stopped" if exists(c["name"]) else "absent"
        print(f"{c['name']:12} {state}")


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "status":
        status()
    elif len(sys.argv) == 3 and sys.argv[1] in ("up", "down") and sys.argv[2] in ("pg", "neo4j"):
        (up if sys.argv[1] == "up" else down)(sys.argv[2])
    else:
        raise SystemExit(__doc__)
