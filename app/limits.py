"""Rate limits kept in Postgres, so they survive restarts and work across servers."""

import hashlib
import hmac
import os
from datetime import timedelta

from fastapi import Request

from app.db import connect


def _setting(name: str, default: int) -> int:
    return int(os.getenv(name, default))


def call_rules() -> tuple[list, list]:
    """(per-visitor rules, whole-demo rules), each as (maximum, window).

    These cap spending: calls last at most 3 minutes, so 25 calls in 30 days is
    at most 75 call minutes. AI model fees are charged on top.
    """
    return ([(_setting("CALLS_PER_VISITOR_10_MIN", 3), timedelta(minutes=10)),
             (_setting("CALLS_PER_VISITOR_DAY", 6), timedelta(days=1))],
            [(_setting("CALLS_PER_DAY", 10), timedelta(days=1)),
             (_setting("CALLS_PER_30_DAYS", 25), timedelta(days=30))])


LOGIN_RULES = ([(5, timedelta(minutes=15))], [(30, timedelta(hours=1))])
ACCESS_RULES = ([(10, timedelta(minutes=15))], [(100, timedelta(hours=1))])


def visitor_id(request: Request) -> str:
    """A keyed hash of the visitor's IP address; the address itself isn't stored."""
    ip = request.client.host if request.client else "unknown"
    # Only trust this header on Vercel, which sets it. Elsewhere anyone can fake it.
    if os.getenv("VERCEL"):
        ip = request.headers.get("x-real-ip", ip)
    key = os.getenv("TOOL_SECRET", "local-development").encode()
    return hmac.new(key, ip.encode(), hashlib.sha256).hexdigest()


def take(bucket: str, who: str, rules: tuple[list, list]) -> bool:
    """Use up one slot if every rule allows it. False means over a limit."""
    per_visitor, overall = rules
    with connect() as conn:
        # One at a time per bucket, so simultaneous requests can't all slip through.
        conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (bucket,))
        for scoped, scope_rules in ((True, per_visitor), (False, overall)):
            for maximum, window in scope_rules:
                query = ("select count(*) as n from rate_events where bucket = %s "
                         "and created_at > now() - %s::interval")
                args = [bucket, window]
                if scoped:
                    query += " and who = %s"
                    args.append(who)
                if conn.execute(query, args).fetchone()["n"] >= maximum:
                    return False
        conn.execute("insert into rate_events (bucket, who) values (%s, %s)", (bucket, who))
    return True
