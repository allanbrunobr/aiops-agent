"""AIOPS-109 toy service: one real bug per round (env BUG=r1|r2|r3).

Bugs outside the families the --no-llm heuristic knows (see PLANO.md):
  r1 toy-ledger   deadlock: two locks taken in inconsistent order
  r2 toy-checkout retry storm: immediate retries, no backoff/jitter/budget
  r3 toy-reports  file descriptor leak: files opened and never closed

Stdlib only. Each line is JSON {level, service, msg} on stdout and is also
shipped to Loki via the push API over ONE persistent HTTP connection opened at
startup (r3 exhausts fds; a per-flush socket would fail too). LOKI_URL=""
disables shipping (unit tests). The error lines are the ones the failure
naturally produces; nothing names the root cause.
"""

from __future__ import annotations

import http.client
import json
import os
import queue
import random
import sys
import threading
import time
import urllib.parse
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

BUG = os.environ.get("BUG", "r1")
SERVICES = {"r1": "toy-ledger", "r2": "toy-checkout", "r3": "toy-reports"}
SERVICE = SERVICES.get(BUG, "toy-unknown")
LOKI = os.environ.get("LOKI_URL", "http://aiops109-loki:3100")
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
            self.conn.connect()  # fd taken before any leak starts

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


# ------------------------------------------------------- round 1: deadlock
class Ledger:
    """Two accounts, one lock each, worker threads apply transfers."""

    def __init__(self, workers: int = 2, write_s: float = 0.02) -> None:
        self.locks = {"A": threading.Lock(), "B": threading.Lock()}
        self.balance = {"A": 1_000_000, "B": 1_000_000}
        self.write_s = write_s
        self.q: queue.Queue[tuple[str, str, int, Future]] = queue.Queue()
        for _ in range(workers):
            threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        while True:
            src, dst, amount, fut = self.q.get()
            t0 = time.monotonic()
            self.transfer(src, dst, amount)
            fut.set_result(int((time.monotonic() - t0) * 1000))

    def transfer(self, src: str, dst: str, amount: int) -> None:
        # BUG (r1): locks taken in argument order (src then dst). A->B and
        # B->A running at the same time deadlock. No timeout, nothing logged.
        with self.locks[src]:
            time.sleep(self.write_s)  # simulated journal write
            with self.locks[dst]:
                self.balance[src] -= amount
                self.balance[dst] += amount

    def submit(self, src: str, dst: str, amount: int) -> Future:
        fut: Future = Future()
        self.q.put((src, dst, amount, fut))
        return fut


def handle_transfer(ledger: Ledger, tx: int, log, wait_s: float = 2.0) -> bool:
    src, dst = random.choice([("A", "B"), ("B", "A")])
    amount = random.randint(1, 500)
    fut = ledger.submit(src, dst, amount)
    try:
        ms = fut.result(timeout=wait_s)
    except FutureTimeout:
        log(
            "ERROR",
            f"POST /transfers tx-{tx} {src}->{dst} 504: transfer timed out after "
            f"{wait_s:.1f}s waiting for result (queue depth={ledger.q.qsize()})",
        )
        return False
    log(
        "INFO",
        f"POST /transfers tx-{tx} {src}->{dst} amount={amount} committed in {ms}ms",
    )
    return True


def run_r1(log, flush, duration_s: float) -> None:
    ledger = Ledger()
    counter = iter(range(1, 10**9))
    lock = threading.Lock()
    t_end = time.time() + duration_s

    def client() -> None:
        while time.time() < t_end:
            with lock:
                tx = next(counter)
            handle_transfer(ledger, tx, log)
            time.sleep(random.uniform(0.05, 0.3))

    for _ in range(4):
        threading.Thread(target=client, daemon=True).start()
    _flush_loop(flush, t_end)


# --------------------------------------------------- round 2: retry storm
class Overloaded(Exception):
    pass


class PricingDependency:
    """Internal dependency with a hard concurrency limit (rejects with 503)."""

    def __init__(self, capacity: int = 4, latency_s: float = 0.1) -> None:
        self.capacity = capacity
        self.latency_s = latency_s
        self.sem = threading.BoundedSemaphore(capacity)
        self.in_flight = 0
        self.attempts = 0
        self.lock = threading.Lock()

    def price(self, items: int) -> int:
        with self.lock:
            self.attempts += 1
        if not self.sem.acquire(blocking=False):
            raise Overloaded(
                f"503 overloaded (in_flight={self.capacity}/{self.capacity})"
            )
        try:
            with self.lock:
                self.in_flight += 1
            time.sleep(self.latency_s)
            return items * 1999
        finally:
            with self.lock:
                self.in_flight -= 1
            self.sem.release()


MAX_ATTEMPTS = 5


def handle_checkout(pricing: PricingDependency, co: int, log) -> bool:
    items = random.randint(1, 5)
    t0 = time.monotonic()
    last = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            total = pricing.price(items)
        except Overloaded as exc:
            last = str(exc)
            if attempt < MAX_ATTEMPTS:
                log(
                    "WARN",
                    f"pricing call rejected: {last}, retrying attempt {attempt + 1}/{MAX_ATTEMPTS}",
                )
                # BUG (r2): retry immediately: no backoff, no jitter, no retry budget.
                continue
            break
        ms = int((time.monotonic() - t0) * 1000)
        log("INFO", f"checkout co-{co} priced total={total / 100:.2f} in {ms}ms")
        return True
    log(
        "ERROR",
        f"checkout co-{co} failed: pricing unavailable after {MAX_ATTEMPTS} attempts "
        f"(last status {last.split()[0] if last else '?'})",
    )
    return False


def run_r2(log, flush, duration_s: float) -> None:
    pricing = PricingDependency()
    rate = float(os.environ.get("R2_RATE", "20"))  # checkouts/s, open loop
    hiccup_at = float(os.environ.get("R2_HICCUP_AT", "30"))
    hiccup_s = float(os.environ.get("R2_HICCUP_S", "10"))
    t_start = time.time()
    t_end = t_start + duration_s
    pool = ThreadPoolExecutor(max_workers=64)

    def driver() -> None:
        co = 0
        while time.time() < t_end:
            el = time.time() - t_start
            pricing.latency_s = 0.4 if hiccup_at <= el < hiccup_at + hiccup_s else 0.1
            co += 1
            pool.submit(handle_checkout, pricing, co, log)
            time.sleep(random.expovariate(rate))

    threading.Thread(target=driver, daemon=True).start()
    _flush_loop(flush, t_end)


# ------------------------------------------------- round 3: fd leak
RECENT: list = []


def write_report(rp: int, out_dir: str) -> tuple[int, OSError | None]:
    """Returns (bytes written, None) or (0, the OSError raised by open/write)."""
    path = os.path.join(out_dir, f"rp-{rp}.json")
    body = json.dumps({"report": rp, "rows": [random.random() for _ in range(20)]})
    try:
        # BUG (r3): file kept in RECENT "for resend" and never closed (no with/close).
        f = open(path, "w")
        f.write(body)
        f.flush()
    except OSError as exc:
        return 0, exc
    RECENT.append(f)
    return len(body), None


def handle_report(rp: int, out_dir: str, log) -> bool:
    size, exc = write_report(rp, out_dir)
    if exc is not None:
        log(
            "ERROR", f"POST /reports rp-{rp} 500: failed to write report rp-{rp}: {exc}"
        )
        return False
    log(
        "INFO",
        f"POST /reports rp-{rp} 201: report rp-{rp} written to {out_dir}/rp-{rp}.json ({size} bytes)",
    )
    return True


def run_r3(log, flush, duration_s: float) -> None:
    out_dir = os.environ.get("R3_DIR", "/tmp/reports")
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        log("ERROR", f"{SERVICE} cannot create report dir {out_dir}: {exc}")
        return
    t_end = time.time() + duration_s
    last = time.time()
    rp = 0
    while time.time() < t_end:
        rp += 1
        handle_report(rp, out_dir, log)
        if time.time() - last > 2:
            flush()
            last = time.time()
        time.sleep(0.2)
    flush()


def _flush_loop(flush, t_end: float) -> None:
    while time.time() < t_end:
        time.sleep(2)
        flush()
    flush()


def main() -> None:
    shipper = Shipper(SERVICE, BUG, LOKI)
    shipper.log("INFO", f"{SERVICE} starting (round {BUG})")
    {"r1": run_r1, "r2": run_r2, "r3": run_r3}[BUG](
        shipper.log, shipper.flush, DURATION_S
    )


if __name__ == "__main__":
    main()
