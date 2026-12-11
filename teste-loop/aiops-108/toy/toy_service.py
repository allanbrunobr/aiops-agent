"""AIOPS-108 toy service — one real bug per round (env BUG=r1|r2|r3).

Stdlib only. Runs an internal load loop against its own handlers and ships its
own log lines to Loki via the push API (no promtail). Labels per stream:
service, round, level. Each line is JSON {level, service, msg}.

The bugs are ordinary code mistakes (see PLANO.md); nothing is "faked" in the
error path: the error lines are emitted by the failure the bug really causes.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
import urllib.request

LOKI = os.environ.get("LOKI_URL", "http://aiops108-loki:3100")
BUG = os.environ.get("BUG", "r1")
SERVICE = {"r1": "toy-orders", "r2": "toy-catalog", "r3": "toy-billing"}[BUG]
RATE_S = float(os.environ.get("RATE_S", "0.2"))
DURATION_S = float(os.environ.get("DURATION_S", "600"))

_buffer: list[tuple[str, str]] = []  # (level, line)


def log(level: str, msg: str) -> None:
    line = json.dumps({"level": level, "service": SERVICE, "msg": msg})
    print(line, flush=True)
    _buffer.append((level, line))


def flush() -> None:
    if not _buffer:
        return
    streams: dict[str, list[list[str]]] = {}
    for level, line in _buffer:
        streams.setdefault(level, []).append([str(time.time_ns()), line])
    body = {
        "streams": [
            {"stream": {"service": SERVICE, "round": BUG, "level": lvl}, "values": vals}
            for lvl, vals in streams.items()
        ]
    }
    req = urllib.request.Request(
        f"{LOKI}/loki/api/v1/push",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=5).read()
        _buffer.clear()
    except OSError as exc:  # keep buffer, retry next flush
        print(f"loki push failed: {exc}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- round 1
class PoolExhausted(Exception):
    pass


class ConnectionPool:
    def __init__(self, size: int) -> None:
        self.size = size
        self.free = list(range(size))

    def acquire(self) -> int:
        if not self.free:
            raise PoolExhausted(f"connection pool exhausted (0/{self.size} available)")
        return self.free.pop()

    def release(self, conn: int) -> None:
        self.free.append(conn)


POOL = ConnectionPool(5)


def handle_order(req_id: int) -> None:
    qty = random.choice([1, 2, 3, -1])  # ~1 in 4 orders is invalid
    conn = POOL.acquire()
    # BUG (r1): release only on the happy path; validation error leaks conn.
    if qty <= 0:
        raise ValueError(f"order {req_id} rejected: invalid quantity {qty}")
    time.sleep(0.005)
    POOL.release(conn)


# ---------------------------------------------------------------- round 2
CACHE: dict[str, bytes] = {}
CACHE_LIMIT_BYTES = 8 * 1024 * 1024  # service self-limit (8 MiB)


def handle_catalog(req_id: int) -> None:
    used = sum(len(v) for v in CACHE.values())
    if used > CACHE_LIMIT_BYTES:
        raise MemoryError(
            f"heap usage above limit ({used // 1024} KiB > {CACHE_LIMIT_BYTES // 1024} KiB), "
            f"cache entries={len(CACHE)}"
        )
    item = random.randint(1, 50)
    # BUG (r2): cache key is the unique request id, never evicted -> unbounded.
    key = f"req-{req_id}-item-{item}"
    CACHE[key] = os.urandom(16 * 1024)


# ---------------------------------------------------------------- round 3
def produce_invoice(req_id: int) -> str:
    cents = random.randint(100, 99999)
    # BUG (r3): amount formatted as pt-BR string instead of a number.
    amount = (
        f"{cents // 100},{cents % 100:02d}" if random.random() < 0.4 else cents / 100
    )
    return json.dumps({"invoice_id": req_id, "amount": amount, "currency": "BRL"})


def consume_invoice(payload: str) -> None:
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise TypeError(
            f"failed to deserialize invoice payload: invalid JSON ({exc})"
        ) from exc
    if not isinstance(data.get("amount"), (int, float)):
        raise TypeError(
            "failed to deserialize invoice payload: schema validation failed: "
            f"field amount expected number, got string {data.get('amount')!r}"
        )


def handle_billing(req_id: int) -> None:
    consume_invoice(produce_invoice(req_id))


HANDLERS = {"r1": handle_order, "r2": handle_catalog, "r3": handle_billing}
PATHS = {"r1": "POST /orders", "r2": "GET /catalog/items", "r3": "POST /invoices"}


def main() -> None:
    handler = HANDLERS[BUG]
    log("INFO", f"{SERVICE} starting (round {BUG})")
    t_end = time.time() + DURATION_S
    req_id = 0
    last_flush = time.time()
    while time.time() < t_end:
        req_id += 1
        t0 = time.time()
        try:
            handler(req_id)
            log(
                "INFO",
                f"{PATHS[BUG]} request {req_id} 200 in {int((time.time() - t0) * 1000)}ms",
            )
        except ValueError as exc:
            log("WARN", f"{PATHS[BUG]} request {req_id} 400: {exc}")
        except Exception as exc:  # the bug surfaces here
            log("ERROR", f"{PATHS[BUG]} request {req_id} 500: {exc}")
        if time.time() - last_flush > 2:
            flush()
            last_flush = time.time()
        time.sleep(RATE_S)
    flush()


if __name__ == "__main__":
    main()
