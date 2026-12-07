"""
A signed-in Flask test client for the experiments.

The application refuses every API call without a session. Experiments call it
as a registrar (the role that sees whole records), with an in-memory user, the
rate limits off and no access log, so that hundreds of thousands of test calls
neither hit the limits nor fill the real log. The role checks and the masking
pass still run on every call.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import access                                      # noqa: E402
import app as webapp                               # noqa: E402

USERS = {name: {"role": name, "hash": ""} for name in access.ROLES}


def prepare(log_file=None, rate_limits=False):
    access.configure(users=USERS, log_file=log_file, rate_limits=rate_limits)
    return webapp


def client(role="registrar"):
    c = webapp.app.test_client()
    access.sign_in(c, role)
    return c
