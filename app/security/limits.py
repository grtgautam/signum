"""Fixed-window rate limits (SEC-11).

In process, not shared. One server is the deployment in the thesis, and the
limiter is a speed bump rather than a quota service; docs/decisions.md says so.
"""

import time
from collections import defaultdict, deque

WINDOWS: dict[str, tuple[int, int]] = {
    "kiosk_codes": (12, 60),        # 12 codes per minute per kiosk
    "register": (5, 3600),          # 5 registrations per hour per IP
    "signin": (10, 900),            # 10 attempts per 15 minutes per IP + account
    "invite_accept": (10, 60),      # 10 per minute per IP
    "pay": (10, 60),                # 10 confirmations per minute per session
    "kiosk_auth": (30, 60),         # 30 authentication attempts per minute per IP
    "demo": (20, 60),               # landing-page demo: 20 issues or retries a minute
}

_hits: dict[str, deque[float]] = defaultdict(deque)


def allow(bucket: str, key: str) -> bool:
    limit, window = WINDOWS[bucket]
    now = time.monotonic()
    q = _hits[f"{bucket}:{key}"]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def reset() -> None:
    """Used by the tests so one test cannot rate limit the next."""
    _hits.clear()
