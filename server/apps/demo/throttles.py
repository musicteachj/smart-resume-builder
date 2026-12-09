import hashlib
import ipaddress

from django.core.cache import DEFAULT_CACHE_ALIAS, caches
from django.core.cache.backends.db import DatabaseCache
from django.db import connection, router
from rest_framework.throttling import SimpleRateThrottle


def _network_ident(ident: str) -> str:
    """An IPv6 address counts as its /64 (one subscriber usually holds a whole /64, so rotating within
    it would otherwise reset the limit). IPv4 stays per address; anything that isn't an IP is used as is."""
    try:
        address = ipaddress.ip_address(ident)
    except ValueError:
        return ident
    if address.version == 6:
        if address.ipv4_mapped:  # ::ffff:a.b.c.d is one IPv4 client
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((int(address), 64), strict=False))  # int: drops any %zone
    return ident


class _DemoStartThrottle(SimpleRateThrottle):
    """Demo starts per client IP (IPv4 per address, IPv6 per /64). Always keyed by IP, even
    for a signed-in caller, so a stale Bearer cannot change the bucket. `get_ident` honors NUM_PROXIES (one
    trusted hop)."""

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": _network_ident(self.get_ident(request))}


class DemoStartHourThrottle(_DemoStartThrottle):
    """The burst guard: counts every attempt, refused or not."""

    scope = "demo-start-hour"


class DemoStartDayThrottle(_DemoStartThrottle):
    """Counts successful starts only. The usual check before the view is a cheap pre-filter: a network already at the
    limit is refused before the bot check is called, and passing it records nothing. The authoritative check is
    `claim`, which the view calls inside the transaction that creates the guest: it re-checks under a per-network
    lock and records the start in that transaction, so the start counts exactly when the guest commits. A failed bot
    check, a full demo, a bad request, or a failure while creating the guest does not use up one of the day's starts,
    and concurrent starts from one network cannot pass the limit (a raced loser is refused after its bot check)."""

    scope = "demo-start-day"

    def throttle_success(self):
        return True  # the pre-filter records nothing: only `claim` adds to the count

    def claim(self, request) -> float | None:
        """Inside the caller's `transaction.atomic()`, before it creates the guest: take this network's lock, re-read
        its successful starts, and either add this one (None) or return the seconds to wait when it is at the limit.

        The lock is `pg_advisory_xact_lock`, so it is released when the caller's transaction commits or rolls back,
        and it is taken before any row the start writes, so every start of one network waits at the same first step
        and no lock cycle can form. The history lives in the database cache, which writes through this same
        connection (a savepoint in the caller's transaction): the record commits with the guest, and a rollback (a
        failure after this call, or the caller's own refusal) takes it back. The cache swallows a failed write, so
        the record is read back, and a start whose record did not land fails (no uncounted guest)."""
        if self.rate is None:
            return None
        backend = caches[DEFAULT_CACHE_ALIAS]  # `self.cache` is the proxy to it
        if not (isinstance(backend, DatabaseCache)
                and router.db_for_write(backend.cache_model_class) == connection.alias):
            raise RuntimeError("demo starts are counted in the database cache on the default connection")
        if not connection.in_atomic_block:
            raise RuntimeError("claim a demo start inside the transaction that creates the guest")
        self.key = self.get_cache_key(request, None)
        lock_id = int.from_bytes(hashlib.blake2b(self.key.encode(), digest_size=8).digest(), "big", signed=True)
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])
        self.now = self.timer()
        self.history = [t for t in self.cache.get(self.key, []) if t > self.now - self.duration]
        if len(self.history) >= self.num_requests:
            # `wait` is None past the limit (older histories may be); then until the oldest start leaves the window.
            return self.wait() or max(1.0, self.duration - (self.now - self.history[-1]))
        # Delete, then write: the write is a new row, not a new version of the old one. A read elsewhere that finds the
        # old row expired deletes it by key, and would otherwise delete this record too once it commits.
        self.cache.delete(self.key)
        self.cache.set(self.key, [self.now, *self.history], self.duration)
        if self.now not in self.cache.get(self.key, []):
            raise RuntimeError("the demo start could not be recorded")
        return None
