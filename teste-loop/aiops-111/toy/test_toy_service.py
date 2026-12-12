"""Unit tests (no network) for the AIOPS-111 toy bugs: each bug really happens
and produces the planned log lines. Loki shipping is off (no Shipper)."""

from __future__ import annotations

import importlib.util
import pathlib
import threading
import time

_SPEC = importlib.util.spec_from_file_location(
    "toy_service_111", pathlib.Path(__file__).with_name("toy_service.py")
)
if _SPEC is None or _SPEC.loader is None:
    raise ImportError("toy_service.py not found next to this test")
toy = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(toy)


class Collect:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []
        self.lock = threading.Lock()

    def __call__(self, level: str, msg: str) -> None:
        with self.lock:
            self.lines.append((level, msg))

    def at(self, level: str) -> list[str]:
        return [m for lv, m in self.lines if lv == level]


# ------------------------------------------------------------------ r1
def test_r1_opposite_row_lock_order_is_detected_as_deadlock():
    db = toy.FakeDB(deadlock_timeout=0.1)
    inv = toy.Inventory(db, step_s=0.05)
    log = Collect()
    with inv.plock:
        inv.pending["sku-1"].add("ord-0")  # keep restock touching ord-1 below
    results: list[bool] = []

    def res() -> None:
        results.append(toy.handle_reservation(inv, 1, "sku-1", log))

    t1 = threading.Thread(target=res)
    t1.start()
    time.sleep(0.01)  # reserve holds orders:ord-1, sleeping before stock
    ok_restock = toy.handle_restock(inv, "sku-1", log)  # stock then orders
    t1.join(timeout=5)
    assert not t1.is_alive(), "detector must break the cycle"
    errors = log.at("ERROR")
    assert len(errors) == 1, log.lines
    assert (
        "psycopg.errors.DeadlockDetected: deadlock detected DETAIL: Process"
        in (errors[0])
    )
    assert "waits for ShareLock on transaction" in errors[0]
    assert results.count(True) + int(ok_restock) == 1  # exactly one victim
    assert db.owner == {}  # all locks released


def test_r1_same_order_never_deadlocks():
    db = toy.FakeDB(deadlock_timeout=0.05)
    inv = toy.Inventory(db, step_s=0.005)
    log = Collect()
    threads = [
        threading.Thread(target=toy.handle_reservation, args=(inv, i, "sku-1", log))
        for i in range(10)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert log.at("ERROR") == []
    assert len(log.at("INFO")) == 10


def test_r1_line_format_info():
    log = Collect()
    inv = toy.Inventory(toy.FakeDB(), step_s=0.0)
    assert toy.handle_reservation(inv, 7, "sku-2", log)
    msg = log.at("INFO")[0]
    assert msg.startswith("POST /reservations ord-7 sku=sku-2 qty=")
    assert "reserved in" in msg


# ------------------------------------------------------------------ r2
def test_r2_429_is_retried_immediately_and_amplifies_calls():
    api = toy.GeoAPI(limit=2, window_s=10.0, latency_s=0.0)
    log = Collect()
    t0 = time.monotonic()
    oks = [toy.handle_geocode(api, n, log) for n in range(1, 4)]
    elapsed = time.monotonic() - t0
    assert oks == [True, True, False]
    assert api.attempts == 2 + toy.MAX_TRIES  # 3rd request burned all tries
    assert elapsed < 0.5, "Retry-After (1s) must be ignored: no wait"
    warns = log.at("WARN")
    assert warns == [
        f"geo-api GET /v1/geocode -> 429 Too Many Requests, retry {k} of 4"
        for k in (2, 3, 4)
    ]
    assert log.at("ERROR") == [
        "GET /geocode addr-3 502: geo-api 429 Too Many Requests (gave up after 4 tries)"
    ]


def test_r2_rejected_requests_count_against_the_limit():
    api = toy.GeoAPI(limit=3, window_s=10.0, latency_s=0.0)
    for _ in range(3):
        api.geocode("x")
    for _ in range(5):
        try:
            api.geocode("x")
        except toy.TooManyRequests as exc:
            assert exc.retry_after == 1
    assert len(api.hits) == 8


# ------------------------------------------------------------------ r3
def test_r3_slow_blocking_audit_starves_the_pool():
    audit = toy.AuditSvc(latency_s=0.5)
    pool = toy.HandlerPool(size=2, accept_s=0.1)
    log = Collect()
    oks = [toy.handle_order(pool, audit, n, log) for n in range(1, 4)]
    # first two take the workers; the third waits 0.1s and is refused
    assert oks[2] is False
    err = log.at("ERROR")[-1]
    assert err.startswith("GET /orders/ord-3 503: no worker available within 0.1s")
    assert "busy=2/2" in err
    time.sleep(0.7)  # let the 0.5s audit calls return
    assert log.at("WARN") == []  # audit < 1s: no slow-audit WARN
    # workers are free again once the audit returns
    assert toy.handle_order(pool, toy.AuditSvc(latency_s=0.0), 9, log)


def test_r3_fast_audit_keeps_up():
    audit = toy.AuditSvc(latency_s=0.001)
    pool = toy.HandlerPool(size=2, accept_s=0.5)
    log = Collect()
    assert all(toy.handle_order(pool, audit, n, log) for n in range(20))
    assert log.at("ERROR") == []


def test_r3_slow_audit_warn_format():
    log = Collect()
    toy.order_handler(toy.AuditSvc(latency_s=1.0), 5, log)()
    assert log.at("WARN")[0].startswith("audit-svc write for ord-5 took ")
    assert log.at("INFO")[0].startswith("GET /orders/ord-5 200 in ")
