"""Tests for toy_service (no network: LOKI_URL="")."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from decimal import Decimal

import pytest  # pyright: ignore[reportMissingImports]  (contract requires pytest)
import toy_service as ts

HERE = os.path.dirname(os.path.abspath(__file__))
# Every blocking call below has an explicit timeout (join/subprocess), so each test < 5 s.


def _quiet_log() -> ts.Logger:
    return ts.Logger("toy-test", stream=io.StringIO())


def _open_fds() -> int:
    for d in ("/dev/fd", "/proc/self/fd"):
        if os.path.isdir(d):
            return len(os.listdir(d))
    raise RuntimeError("cannot count fds")


# ------------------------------------------------------------------ r1 deadlock
class FixedLedger(ts.Ledger):
    """Counterfactual: global lock ordering by account index."""

    def transfer(self, src_idx, dst_idx, amount):
        src, dst = self.accounts[src_idx], self.accounts[dst_idx]
        first, second = sorted((src, dst), key=lambda a: a.id)
        with first.lock, second.lock:
            if src.balance < amount:
                raise ValueError("insufficient funds")
            src.balance -= amount
            self._write_journal(src, dst, amount)
            dst.balance += amount


def _opposite_transfers(ledger: ts.Ledger) -> list[threading.Thread]:
    barrier = threading.Barrier(2)

    def go(a, b):
        barrier.wait()
        ledger.transfer(a, b, Decimal("1.00"))

    ths = [
        threading.Thread(target=go, args=(0, 1), daemon=True),
        threading.Thread(target=go, args=(1, 0), daemon=True),
    ]
    for t in ths:
        t.start()
    for t in ths:
        t.join(1.5)
    return ths


def test_r1_opposite_transfers_deadlock():
    ths = _opposite_transfers(ts.Ledger(n_accounts=2, write_delay=0.1))
    assert all(t.is_alive() for t in ths), "expected both transfers stuck (deadlock)"


def test_r1_counterfactual_lock_ordering_completes():
    ledger = FixedLedger(n_accounts=2, write_delay=0.1)
    ths = _opposite_transfers(ledger)
    assert not any(t.is_alive() for t in ths)
    assert sum(a.balance for a in ledger.accounts) == Decimal("20000.00")


# ------------------------------------------------------------------ r2 fd leak
class FixedPushClient(ts.PushClient):
    """Counterfactual: always release the socket."""

    def deliver(self, notif_id, channel):
        sock = ts.socket.create_connection(self.addr, timeout=2.0)
        self._inflight[notif_id] = sock
        try:
            sock.sendall(f"SEND {notif_id} {channel}\n".encode())
            resp = self._readline(sock)
            if not resp.startswith("200"):
                raise ts.RelayRejected(resp or "empty response")
        finally:
            sock.close()
            self._inflight.pop(notif_id, None)


def _deliver_rejected(client_cls, n: int) -> int:
    relay = ts.Relay(_quiet_log(), reject_rate=1.0).start()
    client = client_cls(relay.addr)
    try:
        before = _open_fds()
        for i in range(n):
            with pytest.raises(ts.RelayRejected):
                client.deliver(f"n-{i}", "sms")
        time.sleep(0.1)
        return _open_fds() - before
    finally:
        client.shutdown()
        relay.stop()


def test_r2_rejected_deliveries_leak_sockets():
    assert _deliver_rejected(ts.PushClient, 20) >= 20


def test_r2_counterfactual_no_leak():
    assert _deliver_rejected(FixedPushClient, 20) <= 2


_EMFILE_SCRIPT = textwrap.dedent("""
    import io, resource, sys
    sys.path.insert(0, {here!r})
    import toy_service as ts
    from test_toy_service import FixedPushClient
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
    relay = ts.Relay(ts.Logger("x", io.StringIO()), reject_rate=1.0).start()
    cls = ts.PushClient if sys.argv[1] == "buggy" else FixedPushClient
    c = cls(relay.addr)
    for i in range(200):
        try:
            c.deliver(f"n-{{i}}", "sms")
        except ts.RelayRejected:
            continue
        except OSError as e:
            print("OSERROR", e.errno, e)
            sys.exit(0)
    print("OK")
""")


def _run_emfile(mode: str) -> str:
    out = subprocess.run(
        [sys.executable, "-c", _EMFILE_SCRIPT.format(here=HERE), mode],
        capture_output=True,
        text=True,
        timeout=4,
        cwd=HERE,
    )
    return out.stdout


def test_r2_leak_reaches_emfile():
    assert "OSERROR 24" in _run_emfile("buggy")


def test_r2_counterfactual_never_emfile():
    assert _run_emfile("fixed").strip() == "OK"


# ------------------------------------------------------------------ r3 poison message
class FixedConsumer(ts.InvoiceConsumer):
    """Counterfactual: dead-letter after 3 deliveries."""

    max_deliveries = 3

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.dead_letters: list[str] = []

    def _on_failure(self, m, exc):
        if m.deliveries >= self.max_deliveries:
            self.dead_letters.append(m.id)
            self.broker.nack(m, requeue=False)
            return
        self.broker.nack(m, requeue=True)


def _run_consumer(consumer_cls, seconds: float = 0.6):
    stream = io.StringIO()
    broker = ts.Broker()
    for amt in ("10.00", "20.00"):
        broker.publish({"invoice": f"INV-{amt}", "customer": "c-1", "amount": amt})
    broker.publish({"invoice": "INV-POISON", "customer": "c-2", "amount": "1.234,56"})
    for amt in ("30.00", "40.00", "50.00"):
        broker.publish({"invoice": f"INV-{amt}", "customer": "c-1", "amount": amt})
    consumer = consumer_cls(
        broker, ts.Logger("toy-test", stream=stream), redelivery_backoff=0.01
    )
    stop = threading.Event()
    t = threading.Thread(target=consumer.run, args=(stop,), daemon=True)
    t.start()
    time.sleep(seconds)
    stop.set()
    t.join(2)
    return consumer, broker, stream.getvalue()


def test_r3_poison_message_blocks_queue():
    consumer, broker, log = _run_consumer(ts.InvoiceConsumer)
    assert consumer.posted == ["INV-10.00", "INV-20.00"]
    assert broker.depth() == 4
    assert log.count('"ERROR"') > 10 and "ConversionSyntax" in log


def test_r3_counterfactual_dlq_unblocks():
    consumer, broker, _ = _run_consumer(FixedConsumer)
    assert consumer.posted == [
        "INV-10.00",
        "INV-20.00",
        "INV-30.00",
        "INV-40.00",
        "INV-50.00",
    ]
    assert consumer.dead_letters and broker.depth() == 0


# ------------------------------------------------------------------ contract / smoke
@pytest.mark.parametrize("bug,svc", sorted(ts.SERVICES.items()))
def test_smoke_json_lines(bug, svc):
    env = dict(os.environ, BUG=bug, LOKI_URL="", DURATION_S="1.5")
    out = subprocess.run(
        [sys.executable, "toy_service.py"],
        env=env,
        cwd=HERE,
        capture_output=True,
        text=True,
        timeout=4,
    )
    lines = [json.loads(x) for x in out.stdout.splitlines() if x.strip()]
    assert lines
    assert all(set(r) == {"level", "service", "msg"} for r in lines)
    assert all(
        r["service"] == svc and r["level"] in {"INFO", "WARN", "ERROR"} for r in lines
    )
    assert any(r["level"] == "INFO" for r in lines)


def test_loki_payload_labels():
    raw = [
        json.dumps({"level": lv, "service": "toy-billrun", "msg": "x"})
        for lv in ("INFO", "ERROR", "INFO")
    ]
    p = ts.build_loki_payload([(1, raw[0]), (2, raw[1]), (3, raw[2])], "r3")
    labels = [s["stream"] for s in p["streams"]]
    assert {"service": "toy-billrun", "round": "r3", "level": "INFO"} in labels
    assert {"service": "toy-billrun", "round": "r3", "level": "ERROR"} in labels
    assert sum(len(s["values"]) for s in p["streams"]) == 3


def test_loki_rejects_non_http_scheme():
    with pytest.raises(ValueError):
        ts.push_to_loki("file:///etc", [], "r1")
