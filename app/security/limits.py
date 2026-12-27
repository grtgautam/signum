"""Fixed-window rate limits (SEC-11).

In process, not shared. One server is the deployment in the thesis, and the
limiter is a speed bump rather than a quota service; docs/decisions.md says so.

Address buckets go through ``allow_ip``, which keys on the normalised
address (security/ip.py): one IPv4 address is one bucket, IPv6 addresses in
one /64 network share a bucket, an unusable address gets its own hashed
bucket and a missing address shares the ``unknown`` bucket. Addresses are
held only in this process's memory, as bucket keys with hit times; nothing
here is written to the database.

The bucket dict is bounded. Calls opportunistically evict queues whose
hits have all expired, and a size cap evicts the least recently used queues
when distinct keys arrive faster than they expire, so an attacker minting
fresh keys cannot grow memory without limit. Evicting a live queue forgets
its hits; that is the accepted cost of the cap, and the cap is far above
the number of sources one server sees in a window.
"""

import time
from collections import deque

from .ip import rate_key

WINDOWS: dict[str, tuple[int, int]] = {
    "kiosk_codes": (12, 60),        # 12 codes per minute per kiosk
    "register": (5, 3600),          # 5 registrations per hour per source address
    "register_check": (30, 300),    # step-1 email check: 30 per 5 min per source address
    # 10 attempts per 15 minutes per source address. The account itself is
    # protected separately by the lockout in security/passwords.py.
    "signin": (10, 900),
    "invite_accept": (10, 60),      # 10 per minute per source address
    "pay": (10, 60),                # 10 confirmations per minute per session
    "kiosk_auth": (30, 60),         # 30 failed kiosk authentications per minute per source address
    "demo": (20, 60),               # landing-page demo: 20 issues or retries a minute
    "staff_search": (20, 300),      # exact plate/order search: 20 per 5 min per account
    "staff_check": (60, 300),       # staff check: 60 exact checks per 5 min per account
    "staff_device_use": (120, 300), # trusted device page/check use per 5 min
    "staff_device_admin": (20, 300),# enroll and revoke: 20 per 5 min per account
    # Opening a payment address. Generous enough for many customers
    # behind one NAT address, far below a flood: a genuine scan is one
    # open plus the same-phone reopen, never dozens a minute.
    "scan": (60, 60),
}

# Upper bound on remembered bucket keys, across all buckets.
_MAX_KEYS = 10_000

# Insertion order doubles as least-recently-used order: allow() moves the
# queue it touched to the end.
_hits: dict[str, deque[float]] = {}
_calls = 0


def _queue_expired(name: str, q: deque[float], now: float) -> bool:
    # True when every hit in this queue is older than its window.
    if not q:
        return True
    bucket = name.partition(":")[0]
    window = WINDOWS.get(bucket, (0, 0))[1]
    return now - q[-1] > window


def _evict_expired(now: float, keep: str) -> None:
    """Drop queues whose hits have all fallen out of their window.

    The front of the dict is the least recently used end, so expired queues
    collect there and a front sweep is enough on most calls. A long-window
    queue at the front can shield shorter-window queues behind it, so every
    1024th call sweeps the whole dict; the size cap bounds it either way.
    """
    global _calls
    _calls += 1
    if _calls % 1024 == 0:
        for name in [n for n, q in _hits.items()
                     if n != keep and _queue_expired(n, q, now)]:
            del _hits[name]
        return
    while _hits:
        name = next(iter(_hits))
        if name == keep or not _queue_expired(name, _hits[name], now):
            break
        del _hits[name]


def allow(bucket: str, key: str) -> bool:
    # Take one slot in a fixed window; True when the call is allowed.
    limit, window = WINDOWS[bucket]
    now = time.monotonic()
    name = f"{bucket}:{key}"
    _evict_expired(now, keep=name)
    q = _hits.pop(name, None)
    if q is None:
        q = deque()
    while q and now - q[0] > window:
        q.popleft()
    allowed = len(q) < limit
    if allowed:
        q.append(now)
    # Reinsert at the end even on a refusal: a queue that is actively
    # refusing is exactly the one the cap must not forget first.
    _hits[name] = q
    while len(_hits) > _MAX_KEYS:
        oldest = next(iter(_hits))
        if oldest == name:
            break
        del _hits[oldest]
    return allowed


def allow_ip(bucket: str, address: str | None) -> bool:
    """Rate limit by source address, grouped as ``rate_key`` groups it."""
    return allow(bucket, rate_key(address))


def reset() -> None:
    """Used by the tests so one test cannot rate limit the next."""
    global _calls
    _hits.clear()
    _calls = 0
