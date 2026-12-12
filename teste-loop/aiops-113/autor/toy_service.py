#!/usr/bin/env python3
"""Toy services for AIOPS-113 (stdlib only, Python 3.12+).

BUG=r1|r2|r3  LOKI_URL=<url or empty>  DURATION_S=<seconds, default 600>
"""

from __future__ import annotations

import collections
import json
import os
import random
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from decimal import ROUND_HALF_UP, Decimal

SERVICES = {"r1": "toy-vaultbook", "r2": "toy-pagerelay", "r3": "toy-billrun"}
MAX_OPEN_FILES = 512


# --------------------------------------------------------------------------- logging
class Logger:
    def __init__(self, service: str, stream=None):
        self.service = service
        self.stream = stream or sys.stdout
        self._lock = threading.Lock()

    def emit(self, level: str, msg: str) -> None:
        line = json.dumps({"level": level, "service": self.service, "msg": msg})
        with self._lock:
            self.stream.write(line + "\n")
            self.stream.flush()

    def info(self, msg: str) -> None:
        self.emit("INFO", msg)

    def warn(self, msg: str) -> None:
        self.emit("WARN", msg)

    def error(self, msg: str) -> None:
        self.emit("ERROR", msg)


def build_loki_payload(lines: list[tuple[int, str]], round_: str) -> dict:
    """lines: [(ts_ns, json_line)] -> Loki push payload grouped by labels."""
    streams: dict[tuple[str, str], list[list[str]]] = collections.OrderedDict()
    for ts_ns, raw in lines:
        try:
            rec = json.loads(raw)
            key = (rec.get("service", "unknown"), rec.get("level", "INFO"))
        except json.JSONDecodeError:
            key = ("unknown", "INFO")
        streams.setdefault(key, []).append([str(ts_ns), raw])
    return {
        "streams": [
            {"stream": {"service": svc, "round": round_, "level": lvl}, "values": vals}
            for (svc, lvl), vals in streams.items()
        ]
    }


def push_to_loki(loki_url: str, lines: list[tuple[int, str]], round_: str) -> None:
    if not loki_url.startswith(("http://", "https://")):
        raise ValueError(f"LOKI_URL must be http(s), got {loki_url!r}")
    body = json.dumps(build_loki_payload(lines, round_)).encode()
    req = urllib.request.Request(  # noqa: S310 - scheme validated above
        loki_url.rstrip("/") + "/loki/api/v1/push",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
        resp.read()


def run_shipper(bug: str, loki_url: str) -> int:
    """Sidecar-style supervisor: runs the service as a child, tees stdout, ships to Loki."""
    env = dict(os.environ, TOY_ROLE="service")
    child = subprocess.Popen(
        [sys.executable, os.path.abspath(__file__)],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    buf: list[tuple[int, str]] = []
    buf_lock = threading.Lock()
    done = threading.Event()

    def flusher() -> None:
        while not done.is_set() or buf:
            done.wait(1.0)
            with buf_lock:
                batch, buf[:] = list(buf), []
            if not batch:
                continue
            try:
                push_to_loki(loki_url, batch, bug)
            except Exception as exc:  # shipping must never kill the service
                sys.stderr.write(
                    f"loki push failed ({len(batch)} lines dropped): {exc}\n"
                )
            if done.is_set() and not buf:
                break

    t = threading.Thread(target=flusher, daemon=True)
    t.start()
    assert child.stdout is not None
    for line in child.stdout:
        line = line.rstrip("\n")
        if not line:
            continue
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
        with buf_lock:
            buf.append((time.time_ns(), line))
    rc = child.wait()
    done.set()
    t.join(timeout=10)
    return rc


def apply_fd_limit(limit: int = MAX_OPEN_FILES) -> None:
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY or soft > limit:
        resource.setrlimit(resource.RLIMIT_NOFILE, (limit, hard))


# --------------------------------------------------------------------------- r1: vaultbook
class Account:
    def __init__(self, acct_id: str, balance: Decimal):
        self.id = acct_id
        self.balance = balance
        self.lock = threading.Lock()


class Ledger:
    def __init__(self, n_accounts: int = 12, write_delay: float = 0.02):
        self.accounts = [
            Account(f"acct-{i:04d}", Decimal("10000.00")) for i in range(n_accounts)
        ]
        self.write_delay = write_delay
        self.journal: list[tuple[str, str, Decimal]] = []
        self._journal_lock = threading.Lock()

    def _write_journal(self, src: Account, dst: Account, amount: Decimal) -> None:
        time.sleep(self.write_delay)  # fsync to the journal volume
        with self._journal_lock:
            self.journal.append((src.id, dst.id, amount))

    def transfer(self, src_idx: int, dst_idx: int, amount: Decimal) -> None:
        src = self.accounts[src_idx]
        dst = self.accounts[dst_idx]
        with src.lock:
            if src.balance < amount:
                raise ValueError(f"insufficient funds in {src.id}")
            src.balance -= amount
            self._write_journal(src, dst, amount)
            with dst.lock:
                dst.balance += amount


class TransferJob:
    def __init__(self, src: int, dst: int, amount: Decimal):
        self.tx = uuid.uuid4().hex[:8]
        self.src, self.dst, self.amount = src, dst, amount
        self.done = threading.Event()
        self.error: Exception | None = None
        self.started = time.monotonic()


def run_vaultbook(
    log: Logger, stop: threading.Event, workers: int = 8, clients: int = 6
) -> None:
    ledger = Ledger()
    jobs: collections.deque[TransferJob] = collections.deque()
    cond = threading.Condition()
    busy = [0]
    completed = [0]

    def worker() -> None:
        while not stop.is_set():
            with cond:
                while not jobs and not stop.is_set():
                    cond.wait(0.5)
                if stop.is_set():
                    return
                job = jobs.popleft()
                busy[0] += 1
            try:
                ledger.transfer(job.src, job.dst, job.amount)
            except ValueError as exc:
                job.error = exc
            finally:
                with cond:
                    busy[0] -= 1
                    completed[0] += 1
                job.done.set()

    def client() -> None:
        rnd = random.Random()
        n = len(ledger.accounts)
        while not stop.is_set():
            src, dst = rnd.sample(range(n), 2)
            amount = Decimal(rnd.randint(1, 50)).quantize(Decimal("0.01"))
            job = TransferJob(src, dst, amount)
            with cond:
                jobs.append(job)
                cond.notify()
            s, d = ledger.accounts[src].id, ledger.accounts[dst].id
            if job.done.wait(2.0):
                ms = int((time.monotonic() - job.started) * 1000)
                if job.error:
                    log.warn(
                        f"POST /v1/transfers 422 tx={job.tx} src={s} dst={d}: {job.error}"
                    )
                else:
                    log.info(
                        f"POST /v1/transfers 201 tx={job.tx} src={s} dst={d} amount={amount} latency_ms={ms}"
                    )
            else:
                log.error(
                    f"POST /v1/transfers 504 Gateway Timeout tx={job.tx} src={s} dst={d}: "
                    f"ledger write did not complete within 2.0s"
                )
            stop.wait(rnd.uniform(0.05, 0.25))

    def monitor() -> None:
        last = 0
        while not stop.wait(10):
            with cond:
                b, q, c = busy[0], len(jobs), completed[0]
            log.info("GET /healthz 200")
            if b >= workers:
                log.warn(
                    f"transfer worker pool saturated: busy={b}/{workers} queued={q} "
                    f"completed_last_10s={c - last}"
                )
            last = c

    def balance_reader() -> None:
        while not stop.wait(3):
            log.info(f"GET /v1/accounts/{random.choice(ledger.accounts).id} 200")

    log.info(
        f"ledger loaded: {len(ledger.accounts)} accounts, transfer workers={workers}"
    )
    for fn, k in (
        (worker, workers),
        (client, clients),
        (monitor, 1),
        (balance_reader, 1),
    ):
        for _ in range(k):
            threading.Thread(target=fn, daemon=True).start()
    stop.wait()


# --------------------------------------------------------------------------- r2: pagerelay
class RelayRejected(Exception):
    pass


class Relay:
    """Tiny line-based upstream relay: 'SEND <id> <channel>\\n' -> '200 OK' | '503 ...'."""

    def __init__(self, log: Logger, reject_rate: float = 0.2, seed: int | None = None):
        self.log = log
        self.reject_rate = reject_rate
        self.rnd = random.Random(seed)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(256)
        self.addr = self.sock.getsockname()
        self._stop = threading.Event()

    def start(self) -> Relay:
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self.sock.close()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError as exc:
                if self._stop.is_set():
                    return
                self.log.error(f"relay: accept() failed: {exc}")
                time.sleep(0.5)
                continue
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(2.0)
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(256)
                    if not chunk:
                        return
                    data += chunk
                if self.rnd.random() < self.reject_rate:
                    conn.sendall(b"503 Service Unavailable\n")
                else:
                    conn.sendall(b"200 OK\n")
            except OSError as exc:
                self.log.warn(f"relay: connection error: {exc}")


class PushClient:
    def __init__(self, addr: tuple[str, int]):
        self.addr = addr
        self._inflight: dict[str, socket.socket] = {}

    def shutdown(self) -> None:
        for s in list(self._inflight.values()):
            s.close()
        self._inflight.clear()

    @staticmethod
    def _readline(sock: socket.socket) -> str:
        data = b""
        while not data.endswith(b"\n"):
            chunk = sock.recv(256)
            if not chunk:
                break
            data += chunk
        return data.decode().strip()

    def deliver(self, notif_id: str, channel: str) -> None:
        sock = socket.create_connection(self.addr, timeout=2.0)
        self._inflight[notif_id] = sock
        sock.sendall(f"SEND {notif_id} {channel}\n".encode())
        resp = self._readline(sock)
        if not resp.startswith("200"):
            raise RelayRejected(resp or "empty response")
        sock.close()
        del self._inflight[notif_id]


def run_pagerelay(log: Logger, stop: threading.Event, senders: int = 4) -> None:
    relay = Relay(log).start()
    client = PushClient(relay.addr)
    counter = [0]
    lock = threading.Lock()
    channels = ("sms", "email", "push", "webhook")

    def sender() -> None:
        rnd = random.Random()
        while not stop.is_set():
            with lock:
                counter[0] += 1
                nid = f"n-{counter[0]:06d}"
            ch = rnd.choice(channels)
            t0 = time.monotonic()
            try:
                client.deliver(nid, ch)
                ms = int((time.monotonic() - t0) * 1000)
                if rnd.random() < 0.1:
                    log.info(
                        f"delivered notification {nid} channel={ch} via relay in {ms}ms"
                    )
            except RelayRejected as exc:
                log.warn(f"relay rejected notification {nid}: {exc}; will retry later")
            except OSError as exc:
                log.error(f"delivery failed for notification {nid} channel={ch}: {exc}")
                stop.wait(0.2)
            stop.wait(rnd.uniform(0.02, 0.06))

    def stats() -> None:
        while not stop.wait(10):
            log.info(f"GET /healthz 200 sent_total={counter[0]}")

    log.info(
        f"pagerelay started pid={os.getpid()} relay={relay.addr[0]}:{relay.addr[1]} senders={senders}"
    )
    for _ in range(senders):
        threading.Thread(target=sender, daemon=True).start()
    threading.Thread(target=stats, daemon=True).start()
    stop.wait()


# --------------------------------------------------------------------------- r3: billrun
class Message:
    def __init__(self, msg_id: str, body: str):
        self.id = msg_id
        self.body = body
        self.deliveries = 0


class Broker:
    """In-memory ordered queue with ack/nack semantics (one consumer per partition)."""

    def __init__(self):
        self._q: collections.deque[Message] = collections.deque()
        self._cond = threading.Condition()
        self._seq = 0
        self.first_enqueued: dict[str, float] = {}

    def publish(self, body: dict) -> Message:
        with self._cond:
            self._seq += 1
            m = Message(f"m-{self._seq:06d}", json.dumps(body))
            self._q.append(m)
            self.first_enqueued[m.id] = time.monotonic()
            self._cond.notify()
            return m

    def get(self, timeout: float = 0.5) -> Message | None:
        with self._cond:
            if not self._q and not self._cond.wait(timeout):
                return None
            if not self._q:
                return None
            m = self._q.popleft()
            m.deliveries += 1
            return m

    def ack(self, m: Message) -> None:
        with self._cond:
            self.first_enqueued.pop(m.id, None)

    def nack(self, m: Message, requeue: bool = True) -> None:
        with self._cond:
            if requeue:
                self._q.appendleft(m)  # preserve ordering for the partition
                self._cond.notify()
            else:
                self.first_enqueued.pop(m.id, None)

    def depth(self) -> int:
        with self._cond:
            return len(self._q)

    def oldest_age(self) -> float:
        with self._cond:
            if not self.first_enqueued:
                return 0.0
            return time.monotonic() - min(self.first_enqueued.values())


TAX_RATE = Decimal("0.21")


class InvoiceConsumer:
    def __init__(self, broker: Broker, log: Logger, redelivery_backoff: float = 0.5):
        self.broker = broker
        self.log = log
        self.redelivery_backoff = redelivery_backoff
        self.posted: list[str] = []

    def process(self, m: Message) -> None:
        try:
            data = json.loads(m.body)
        except json.JSONDecodeError as exc:
            raise ValueError(f"malformed message body: {exc}") from exc
        amount = Decimal(data["amount"]).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        tax = (amount * TAX_RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        self.posted.append(data["invoice"])
        if len(self.posted) % 5 == 0:
            self.log.info(
                f"invoice {data['invoice']} posted customer={data['customer']} amount={amount} tax={tax}"
            )

    def _on_failure(self, m: Message, exc: Exception) -> None:
        self.log.error(
            f"consumer invoices.created: failed to process message {m.id} "
            f"(delivery {m.deliveries}): {type(exc).__name__}: {exc}; nack requeue=true"
        )
        self.broker.nack(m, requeue=True)
        time.sleep(self.redelivery_backoff)

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            m = self.broker.get()
            if m is None:
                continue
            try:
                self.process(m)
            except Exception as exc:
                self._on_failure(m, exc)
                continue
            self.broker.ack(m)


def run_billrun(
    log: Logger, stop: threading.Event, partner_import_at: float = 10.0
) -> None:
    broker = Broker()
    consumer = InvoiceConsumer(broker, log)
    inv = [0]

    def next_invoice(amount: str) -> dict:
        inv[0] += 1
        return {
            "invoice": f"INV-{inv[0]:06d}",
            "customer": f"c-{random.randint(100, 999)}",
            "amount": amount,
        }

    def checkout_producer() -> None:
        rnd = random.Random()
        while not stop.wait(rnd.uniform(0.05, 0.15)):
            broker.publish(next_invoice(f"{rnd.uniform(5, 900):.2f}"))

    def partner_import() -> None:
        if stop.wait(partner_import_at):
            return
        log.info(
            "partner import job started: source=sftp://partner-eu/exports/invoices_daily.csv"
        )
        rows = [
            "89.90",
            "1.234,56",
            "12,00",
            "450.00",
            "2.019,99",
            "75.10",
            "310,45",
            "19.99",
            "1.100,00",
            "64.30",
            "980,10",
            "15.00",
            "3.400,00",
            "120.75",
        ]
        for r in rows:
            broker.publish(next_invoice(r))
        log.info(
            f"partner import job finished: {len(rows)} invoices published to invoices.created"
        )

    def lag_monitor() -> None:
        while not stop.wait(5):
            d, age = broker.depth(), broker.oldest_age()
            log.info(f"GET /healthz 200 posted_total={len(consumer.posted)}")
            if age > 10:
                log.warn(
                    f"consumer lag on invoices.created: depth={d} oldest_age_s={age:.1f}"
                )

    log.info(
        "billrun consumer subscribed to invoices.created (partition=0, prefetch=1)"
    )
    for fn in (checkout_producer, partner_import, lag_monitor):
        threading.Thread(target=fn, daemon=True).start()
    threading.Thread(target=consumer.run, args=(stop,), daemon=True).start()
    stop.wait()


# --------------------------------------------------------------------------- main
RUNNERS = {"r1": run_vaultbook, "r2": run_pagerelay, "r3": run_billrun}


def run_service(bug: str, duration: float) -> int:
    log = Logger(SERVICES[bug])
    apply_fd_limit()
    stop = threading.Event()
    threading.Timer(duration, stop.set).start()
    log.info(
        f"starting {SERVICES[bug]} pid={os.getpid()} python={sys.version.split()[0]}"
    )
    RUNNERS[bug](log, stop)
    log.info(f"shutting down {SERVICES[bug]} after {duration:.0f}s")
    sys.stdout.flush()
    os._exit(0)  # worker threads may still be blocked; do not wait on them


def main() -> int:
    bug = os.environ.get("BUG", "r1")
    if bug not in SERVICES:
        sys.stderr.write(f"BUG must be one of {sorted(SERVICES)}, got {bug!r}\n")
        return 2
    duration = float(os.environ.get("DURATION_S", "600"))
    loki = os.environ.get("LOKI_URL", "")
    if loki and os.environ.get("TOY_ROLE") != "service":
        return run_shipper(bug, loki)
    return run_service(bug, duration)


if __name__ == "__main__":
    sys.exit(main())
