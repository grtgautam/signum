"""Source-address handling for security events and rate limits.

A raw IP address is never stored on a security event. What is stored is a
pseudonymous source reference: a keyed hash of the normalised address. The
hashing key is derived from the server secret and the UTC day, and the hash
message is bound to one organisation (or to the platform), so the same
address gives the same reference only for the same organisation on the same
day. A reference is pseudonymised, not anonymous: whoever holds the secret
can test a candidate address against a stored reference.

Normalisation keeps the whole IPv4 address (a /32) but only the first 64
bits of an IPv6 address (its /64 network), because the lower bits of an IPv6
address often identify one device and change over time. IPv4-mapped IPv6
addresses are unwrapped to the IPv4 form, so one connection does not get two
references just because the stack reported it in the other family. A device
that really connects over both families (dual stack) still gets two
unrelated references, and many people behind one NAT or shared connection
share one reference: a reference names a connection, not a person.

This module is pure standard library apart from the ``Request`` type used
for annotation, so it can be imported and tested on its own.
"""

import hashlib
import hmac
import ipaddress
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import Request

# How long a stored source hash may be shown. After this the reference is
# masked and the hash is removed by the cleanup that runs on event writes
# (see services/events.py).
HASH_TTL = timedelta(days=30)

_DOMAIN = "signum:source-ref:v1"


def client_address(request: "Request") -> str | None:
    """The address the server saw for this request, or ``None``.

    There is deliberately no fallback such as ``0.0.0.0``: a made-up address
    would give unrelated requests one shared reference and one shared rate
    limit bucket. Callers handle ``None`` explicitly instead.
    """
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    if not isinstance(host, str):
        return None
    host = host.strip()
    return host or None


def normalize_address(value: str | None) -> str | None:
    """Canonical form of an address, or ``None`` when it is not usable.

    IPv4 becomes ``"203.0.113.44/32"`` (the full address) and IPv6 becomes
    its /64 network, for example ``"2001:db8:1:2::/64"``. An IPv4-mapped
    IPv6 address unwraps to the IPv4 form. A zone suffix (``%eth0``) and
    surrounding whitespace are stripped.

    Empty, invalid, unspecified (``0.0.0.0``, ``::``), CIDR, host:port and
    leading-zero IPv4 forms all return ``None``. This function never raises.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or "/" in text:
        return None
    if "%" in text:
        text, _, zone = text.partition("%")
        # A zone is a local interface name; it is not part of the source
        # identity. An empty or malformed zone makes the whole value unusable.
        if not zone or any(ch.isspace() or ch in "/%:" for ch in zone):
            return None
        text = text.strip()
        if not text:
            return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        # Covers garbage, host:port, bracketed forms and IPv4 octets with
        # leading zeros, which ipaddress rejects.
        return None
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is not None:
            address = mapped
    if address.is_unspecified:
        return None
    if isinstance(address, ipaddress.IPv4Address):
        return f"{address}/32"
    network = ipaddress.ip_network(f"{address}/64", strict=False)
    return f"{network.network_address}/64"


def rate_key(value: str | None) -> str:
    """The rate limit bucket key for a source address.

    A valid address keys on its normalised form, so IPv6 addresses in one
    /64 share a bucket and an IPv4-mapped form shares the IPv4 bucket. An
    invalid but non-empty value keys on a bounded hash of the raw text, so
    distinct garbage stays in distinct buckets and a huge value cannot grow
    the limiter's memory. Only a missing or empty address is ``"unknown"``,
    one shared bucket for requests the server could not attribute at all.
    """
    normalized = normalize_address(value)
    if normalized is not None:
        return normalized
    if value is None:
        return "unknown"
    raw = value.strip() if isinstance(value, str) else repr(value)
    if not raw:
        return "unknown"
    digest = hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()
    return f"invalid:{digest[:16]}"


def _as_day(day: date | datetime | str | None) -> date:
    # Coerce a date, datetime, ISO text or None into a UTC date.
    if day is None:
        return datetime.now(timezone.utc).date()
    if isinstance(day, datetime):
        if day.tzinfo is None:
            day = day.replace(tzinfo=timezone.utc)
        return day.astimezone(timezone.utc).date()
    if isinstance(day, date):
        return day
    if isinstance(day, str):
        return date.fromisoformat(day.strip())
    raise TypeError("day must be a date, a datetime, an ISO date string or None")


def source_hash(
    secret: str | bytes | None,
    organisation_id: str | None,
    value: str | None,
    *,
    day: date | datetime | str | None = None,
) -> str | None:
    """The 16-hex-character pseudonymous reference hash for an address.

    Returns ``None`` when the address is missing or unusable. Raises
    ``ValueError`` when the address is usable but no secret was given:
    silently storing an unkeyed hash of an address would be reversible by
    trying every address, so a missing secret is a configuration error.

    The daily key is HMAC-SHA256 of a domain-separated label and the UTC
    day, keyed by ``secret``. The hash itself is HMAC-SHA256 under that
    daily key over a domain-separated message binding the organisation
    (``"platform"`` when there is none) and the normalised address,
    truncated to 16 hex characters (64 bits).
    """
    normalized = normalize_address(value)
    if normalized is None:
        return None
    if isinstance(secret, str):
        secret_bytes = secret.encode("utf-8")
    elif isinstance(secret, (bytes, bytearray)):
        secret_bytes = bytes(secret)
    else:
        secret_bytes = b""
    if not secret_bytes:
        raise ValueError("a secret is required to hash a source address")
    day_text = _as_day(day).isoformat()
    daily_key = hmac.new(
        secret_bytes,
        f"{_DOMAIN}:key:{day_text}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    scope = organisation_id if isinstance(organisation_id, str) and organisation_id else "platform"
    message = f"{_DOMAIN}:{scope}:{normalized}".encode("utf-8")
    return hmac.new(daily_key, message, hashlib.sha256).hexdigest()[:16]
