"""AIOPS-111 toy service: one real, unseen bug per round (env BUG=r1|r2|r3).

  r1 toy-inventory  DB deadlock: SELECT ... FOR UPDATE row locks taken in
                    opposite order by reserve() and restock() (simulated DB
                    with a Postgres-like deadlock detector)
  r2 toy-geo        retry storm: 429 Too Many Requests retried immediately,
                    Retry-After ignored, no backoff/jitter
  r3 toy-orders     thread pool starvation: blocking audit call without
                    timeout inside a fixed 8-thread handler pool

Stdlib only. Each line is JSON {level, service, msg} on stdout and is also
shipped to Loki via the push API. LOKI_URL="" disables shipping (unit tests).
The error lines are the ones the failure naturally produces (the DB / API
text is passed through as is); nothing names the root cause.
"""

from __future__ import annotations

import collections
import http.client
import itertools
import json
import os
import queue
import random
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

BUG = os.environ.get("BUG", "r1")
SERVICES = {"r1": "toy-inventory", "r2": "toy-geo", "r3": "toy-orders"}
SERVICE = SERVICES.get(BUG, "toy-unknown")
LOKI = os.environ.get("LOKI_URL", "http://aiops111-loki:3100")
DURATION_S = float(os.environ.get("DURATION_S", "600"))


# ------------------------------------------------------------------ logging
class Shipper:
    def __init__(self, service: str, round_: str, loki_url: str) -> None:
        self.service = service
        self.round = round_
        self.buffer: list[tuple[str, str, str]] = []  # (level, ts_ns, line)
        self.lock = threading.Lock()
        self.conn: http.client.HTTPConnection | None = None
        if loki_url:
            u = urllib.parse.urlsplit(loki_url)
            if not u.hostname:
                raise ValueError(f"LOKI_URL without host: {loki_url!r}")
            self.conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=5)

    def log(self, level: str, msg: str) -> None:
        line = json.dumps({"level": level, "service": self.service, "msg": msg})
        print(line, flush=True)
        with self.lock:
            self.buffer.append((level, str(time.time_ns()), line))

    def flush(self) -> None:
        with self.lock:
            batch, self.buffer = self.buffer, []
        if not batch or self.conn is None:
            return
        streams: dict[str, list[list[str]]] = {}
        for level, ts, line in batch:
            streams.setdefault(level, []).append([ts, line])
        body = json.dumps(
            {
                "streams": [
                    {
                        "stream": {
                            "service": self.service,
                            "round": self.round,
                            "level": lvl,
                        },
                        "values": vals,
                    }
                    for lvl, vals in streams.items()
                ]
            }
        )
        try:
            self.conn.request(
                "POST",
                "/loki/api/v1/push",
                body=body,
                headers={"Content-Type": "application/json"},
            )
            self.conn.getresponse().read()
        except (OSError, http.client.HTTPException) as exc:
            print(f"loki push failed: {exc}", file=sys.stderr, flush=True)
            with self.lock:  # keep lines for the next flush
                self.buffer[:0] = batch
            try:  # reconnect on the next flush (http.client reconnects lazily)
                self.conn.close()
            except OSError as close_exc:
                print(
                    f"loki connection close failed: {close_exc}",
                    file=sys.stderr,
                    flush=True,
                )


def _flush_loop(flush, t_end: float) -> None:
    while time.time() < t_end:
        time.sleep(2)
        flush()
    flush()


# ------------------------------------------- round 1: DB row-lock deadlock
class DeadlockDetected(Exception):
    """Same name and text as psycopg.errors.DeadlockDetected (SQLSTATE 40P01)."""


class FakeDB:
    """In-memory rows with Postgres-like FOR UPDATE locks and deadlock check.

    A waiter that has waited ``deadlock_timeout`` looks for a cycle in the
    wait-for graph; if found, its own transaction is aborted with the
    Postgres message and its locks are released (the other one proceeds).
    Without a cycle it keeps waiting (lock_timeout = 0, the default).
    """

    def __init__(self, deadlock_timeout: float = 1.0) -> None:
        self.deadlock_timeout = deadlock_timeout
        self.cond = threading.Condition()
        self.owner: dict[str, Tx] = {}  # row key -> tx holding FOR UPDATE
        self.waits_for: dict[Tx, Tx] = {}
        self._xid = itertools.count(48_100)
        self._pid = itertools.count(2_310)

    def begin(self) -> Tx:
        return Tx(self, next(self._xid), next(self._pid))

    def _cycle(self, start: Tx) -> list[Tx] | None:
        path, cur = [start], self.waits_for.get(start)
        while cur is not None and cur not in path:
            path.append(cur)
            cur = self.waits_for.get(cur)
        return path if cur is start else None

    def select_for_update(self, tx: Tx, key: str) -> None:
        with self.cond:
            t0 = time.monotonic()
            checked = False
            while key in self.owner and self.owner[key] is not tx:
                self.waits_for[tx] = self.owner[key]
                waited = time.monotonic() - t0
                if not checked and waited >= self.deadlock_timeout:
                    checked = True
                    cycle = self._cycle(tx)
                    if cycle:
                        del self.waits_for[tx]
                        self._release(tx)
                        raise DeadlockDetected(_pg_deadlock_text(cycle))
                timeout = None if checked else self.deadlock_timeout - waited
                self.cond.wait(timeout)
            self.waits_for.pop(tx, None)
            self.owner[key] = tx
            tx.held.append(key)

    def _release(self, tx: Tx) -> None:
        for key in tx.held:
            if self.owner.get(key) is tx:
                del self.owner[key]
        tx.held.clear()
        self.cond.notify_all()

    def end(self, tx: Tx) -> None:
        with self.cond:
            self._release(tx)


def _pg_deadlock_text(cycle: list[Tx]) -> str:
    parts = []
    for i, tx in enumerate(cycle):
        holder = cycle[(i + 1) % len(cycle)]
        parts.append(
            f"Process {tx.pid} waits for ShareLock on transaction {holder.xid}; "
            f"blocked by process {holder.pid}."
        )
    return "deadlock detected DETAIL: " + " ".join(parts)


class Tx:
    def __init__(self, db: FakeDB, xid: int, pid: int) -> None:
        self.db, self.xid, self.pid = db, xid, pid
        self.held: list[str] = []

    def for_update(self, key: str) -> None:
        self.db.select_for_update(self, key)

    def commit(self) -> None:
        self.db.end(self)

    rollback = commit


class Inventory:
    def __init__(self, db: FakeDB, step_s: float = 0.01) -> None:
        self.db = db
        self.step_s = step_s
        self.pending: dict[str, set[str]] = collections.defaultdict(set)
        self.plock = threading.Lock()

    def reserve(self, order: str, sku: str) -> None:
        with self.plock:
            self.pending[sku].add(order)
        tx = self.db.begin()
        try:
            # SELECT * FROM orders WHERE id=$1 FOR UPDATE
            tx.for_update(f"orders:{order}")
            time.sleep(self.step_s)  # validate order
            # SELECT * FROM stock WHERE sku=$2 FOR UPDATE
            tx.for_update(f"stock:{sku}")
            time.sleep(self.step_s / 2)
            tx.commit()
        except DeadlockDetected:
            tx.rollback()
            raise
        finally:
            with self.plock:
                self.pending[sku].discard(order)

    def restock(self, sku: str) -> int:
        tx = self.db.begin()
        try:
            # BUG (r1): opposite order to reserve(): stock first, then orders.
            tx.for_update(f"stock:{sku}")
            time.sleep(self.step_s)
            with self.plock:
                orders = sorted(self.pending[sku])
            for order in orders:  # SELECT ... FROM orders WHERE sku=$1 FOR UPDATE
                tx.for_update(f"orders:{order}")
            tx.commit()
            return len(orders)
        except DeadlockDetected:
            tx.rollback()
            raise


def handle_reservation(inv: Inventory, n: int, sku: str, log) -> bool:
    qty = random.randint(1, 3)
    t0 = time.monotonic()
    try:
        inv.reserve(f"ord-{n}", sku)
    except DeadlockDetected as exc:
        log(
            "ERROR",
            f"POST /reservations ord-{n} 500: psycopg.errors.DeadlockDetected: {exc}",
        )
        return False
    ms = int((time.monotonic() - t0) * 1000)
    log("INFO", f"POST /reservations ord-{n} sku={sku} qty={qty} reserved in {ms}ms")
    return True


def handle_restock(inv: Inventory, sku: str, log) -> bool:
    t0 = time.monotonic()
    try:
        k = inv.restock(sku)
    except DeadlockDetected as exc:
        log("ERROR", f"restock {sku} failed: psycopg.errors.DeadlockDetected: {exc}")
        return False
    ms = int((time.monotonic() - t0) * 1000)
    log("INFO", f"restock {sku} applied to {k} pending orders in {ms}ms")
    return True


def run_r1(log, flush, duration_s: float) -> None:
    inv = Inventory(FakeDB(), step_s=float(os.environ.get("R1_STEP_S", "0.02")))
    skus = [f"sku-{i}" for i in range(1, 4)]  # few hot skus
    counter = itertools.count(1)
    clock = threading.Lock()
    t_end = time.time() + duration_s

    def client() -> None:
        while time.time() < t_end:
            with clock:
                n = next(counter)
            handle_reservation(inv, n, random.choice(skus), log)
            time.sleep(random.uniform(0.05, 0.15))

    def restocker() -> None:
        while time.time() < t_end:
            handle_restock(inv, random.choice(skus), log)
            time.sleep(random.uniform(0.2, 0.4))

    for _ in range(4):
        threading.Thread(target=client, daemon=True).start()
    threading.Thread(target=restocker, daemon=True).start()
    _flush_loop(flush, t_end)


# ------------------------------- round 2: retry storm on 429 (Retry-After)
class TooManyRequests(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("429 Too Many Requests")
        self.retry_after = retry_after


class GeoAPI:
    """Rate limit: ``limit`` requests per sliding ``window_s``. Like many API
    gateways, every request counts, rejected ones included."""

    def __init__(
        self, limit: int = 10, window_s: float = 1.0, latency_s: float = 0.04
    ) -> None:
        self.limit, self.window_s, self.latency_s = limit, window_s, latency_s
        self.hits: collections.deque[float] = collections.deque()
        self.lock = threading.Lock()
        self.attempts = 0

    def geocode(self, addr: str) -> tuple[float, float]:
        now = time.monotonic()
        with self.lock:
            self.attempts += 1
            while self.hits and now - self.hits[0] >= self.window_s:
                self.hits.popleft()
            over = len(self.hits) >= self.limit
            self.hits.append(now)
        if over:
            raise TooManyRequests(retry_after=1)
        time.sleep(self.latency_s)
        h = sum(map(ord, addr))
        return (-23.5 + (h % 100) / 1000, -46.6 + (h % 77) / 1000)


MAX_TRIES = 4


def handle_geocode(api: GeoAPI, n: int, log) -> bool:
    t0 = time.monotonic()
    for attempt in range(1, MAX_TRIES + 1):
        try:
            lat, lon = api.geocode(f"addr-{n}")
        except TooManyRequests as exc:
            if attempt < MAX_TRIES:
                log(
                    "WARN",
                    f"geo-api GET /v1/geocode -> {exc}, retry {attempt + 1} of {MAX_TRIES}",
                )
                # BUG (r2): exc.retry_after ignored; retry now, no backoff/jitter.
                continue
            log(
                "ERROR",
                f"GET /geocode addr-{n} 502: geo-api {exc} (gave up after {MAX_TRIES} tries)",
            )
            return False
        ms = int((time.monotonic() - t0) * 1000)
        log("INFO", f"GET /geocode addr-{n} 200 lat={lat:.4f} lon={lon:.4f} in {ms}ms")
        return True
    return False


def run_r2(log, flush, duration_s: float) -> None:
    api = GeoAPI()
    rate = float(os.environ.get("R2_RATE", "8"))  # req/s, open loop
    burst_every = float(os.environ.get("R2_BURST_EVERY", "20"))
    burst_n = int(os.environ.get("R2_BURST_N", "12"))
    t_start = time.time()
    t_end = t_start + duration_s
    pool = ThreadPoolExecutor(max_workers=64)
    counter = itertools.count(1)

    def driver() -> None:
        next_burst = t_start + 5
        while time.time() < t_end:
            if time.time() >= next_burst:  # batch import: burst of requests
                for _ in range(burst_n):
                    pool.submit(handle_geocode, api, next(counter), log)
                next_burst += burst_every
            pool.submit(handle_geocode, api, next(counter), log)
            time.sleep(random.expovariate(rate))

    threading.Thread(target=driver, daemon=True).start()
    _flush_loop(flush, t_end)


# ----------------------------------------- round 3: thread pool starvation
class AuditSvc:
    def __init__(self, latency_s: float = 0.005) -> None:
        self.latency_s = latency_s

    def write(self, order: str) -> None:
        time.sleep(self.latency_s)  # BUG (r3): blocking call, no timeout


class HandlerPool:
    """Fixed pool of ``size`` worker threads fed by a queue; a request that
    does not get a worker within ``accept_s`` is refused with 503."""

    def __init__(self, size: int = 8, accept_s: float = 2.0) -> None:
        self.size, self.accept_s = size, accept_s
        self.q: queue.Queue = queue.Queue()
        self.busy = 0
        self.lock = threading.Lock()
        for _ in range(size):
            threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        while True:
            fn, started, state = self.q.get()
            with self.lock:
                if state["cancelled"]:
                    continue
                state["started"] = True
                self.busy += 1
            started.set()
            try:
                fn()
            finally:
                with self.lock:
                    self.busy -= 1

    def submit(self, fn) -> tuple[bool, int, int]:
        """Returns (got_worker, busy, queued) at accept time."""
        started = threading.Event()
        state = {"cancelled": False, "started": False}
        self.q.put((fn, started, state))
        if started.wait(self.accept_s):
            return True, 0, 0
        with self.lock:
            if state["started"]:
                return True, 0, 0
            state["cancelled"] = True
            return False, self.busy, self.q.qsize()


def order_handler(audit: AuditSvc, n: int, log):
    def run() -> None:
        t0 = time.monotonic()
        time.sleep(0.005)  # read order
        a0 = time.monotonic()
        audit.write(f"ord-{n}")
        audit_ms = int((time.monotonic() - a0) * 1000)
        if audit_ms >= 1000:
            log("WARN", f"audit-svc write for ord-{n} took {audit_ms}ms")
        ms = int((time.monotonic() - t0) * 1000)
        log("INFO", f"GET /orders/ord-{n} 200 in {ms}ms")

    return run


def handle_order(pool: HandlerPool, audit: AuditSvc, n: int, log) -> bool:
    ok, busy, queued = pool.submit(order_handler(audit, n, log))
    if not ok:
        log(
            "ERROR",
            f"GET /orders/ord-{n} 503: no worker available within "
            f"{pool.accept_s:.1f}s (busy={busy}/{pool.size}, queued={queued})",
        )
    return ok


def run_r3(log, flush, duration_s: float) -> None:
    audit = AuditSvc()
    pool = HandlerPool()
    rate = float(os.environ.get("R3_RATE", "10"))
    slow_at = float(os.environ.get("R3_SLOW_AT", "10"))
    t_start = time.time()
    t_end = t_start + duration_s
    acceptors = ThreadPoolExecutor(max_workers=128)  # connection threads
    counter = itertools.count(1)

    def driver() -> None:
        while time.time() < t_end:
            audit.latency_s = 3.0 if time.time() - t_start >= slow_at else 0.005
            acceptors.submit(handle_order, pool, audit, next(counter), log)
            time.sleep(random.expovariate(rate))

    threading.Thread(target=driver, daemon=True).start()
    _flush_loop(flush, t_end)


def main() -> None:
    shipper = Shipper(SERVICE, BUG, LOKI)
    shipper.log("INFO", f"{SERVICE} starting (round {BUG})")
    {"r1": run_r1, "r2": run_r2, "r3": run_r3}[BUG](
        shipper.log, shipper.flush, DURATION_S
    )


if __name__ == "__main__":
    main()
