"""AIOPS-109 unit tests for the toy service. No network: LOKI_URL is empty.

They prove each bug really produces its defect and the log line it emits.
Run on the local test queue (supervisor), not on the orchestration machine.
"""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeout

import pytest

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    "toy_service_109", HERE / "toy_service.py"
)
assert _spec and _spec.loader
toy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(toy)


class Capture:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []
        self.lock = threading.Lock()

    def __call__(self, level: str, msg: str) -> None:
        with self.lock:
            self.lines.append((level, msg))

    def levels(self, level: str) -> list[str]:
        return [m for lv, m in self.lines if lv == level]


# ---------------------------------------------------------------- shipper
def test_shipper_without_loki_has_no_connection_and_flush_is_noop(capsys):
    s = toy.Shipper("toy-x", "r9", "")
    assert s.conn is None
    s.log("ERROR", "boom")
    s.flush()
    out = capsys.readouterr().out
    assert '"level": "ERROR"' in out and '"service": "toy-x"' in out


def test_shipper_rejects_url_without_host():
    with pytest.raises(ValueError):
        toy.Shipper("toy-x", "r9", "http://")


# ---------------------------------------------------------------- r1 deadlock
def test_r1_opposite_transfers_deadlock():
    ledger = toy.Ledger(workers=2, write_s=0.1)
    f1 = ledger.submit("A", "B", 1)
    f2 = ledger.submit("B", "A", 1)
    with pytest.raises(FutureTimeout):
        f1.result(timeout=1.0)
    with pytest.raises(FutureTimeout):
        f2.result(timeout=0.1)
    # both locks held forever by the stuck workers
    assert ledger.locks["A"].locked() and ledger.locks["B"].locked()


def test_r1_same_direction_transfers_complete():
    ledger = toy.Ledger(workers=2, write_s=0.01)
    futs = [ledger.submit("A", "B", 10) for _ in range(5)]
    assert all(isinstance(f.result(timeout=2), int) for f in futs)
    assert ledger.balance == {"A": 1_000_000 - 50, "B": 1_000_000 + 50}


def test_r1_handler_logs_timeout_after_deadlock():
    ledger = toy.Ledger(workers=2, write_s=0.1)
    ledger.submit("A", "B", 1)
    ledger.submit("B", "A", 1)
    cap = Capture()
    assert toy.handle_transfer(ledger, 7, cap, wait_s=0.5) is False
    (msg,) = cap.levels("ERROR")
    assert "tx-7" in msg and "504" in msg and "queue depth=" in msg


# ---------------------------------------------------------------- r2 retry storm
def test_r2_retries_immediately_and_amplifies_calls():
    pricing = toy.PricingDependency(capacity=1, latency_s=0.3)
    cap = Capture()
    holder = threading.Thread(target=toy.handle_checkout, args=(pricing, 1, cap))
    holder.start()
    deadline = time.monotonic() + 2
    while pricing.in_flight == 0:
        assert time.monotonic() < deadline, "holder never reached pricing"
        time.sleep(0.001)
    assert toy.handle_checkout(pricing, 2, cap) is False
    holder.join()
    # 1 call for co-1 + MAX_ATTEMPTS for co-2: no backoff, all burned while busy
    assert pricing.attempts == 1 + toy.MAX_ATTEMPTS
    assert len(cap.levels("WARN")) == toy.MAX_ATTEMPTS - 1
    (err,) = cap.levels("ERROR")
    assert (
        "co-2" in err and f"after {toy.MAX_ATTEMPTS} attempts" in err and "503" in err
    )
    assert len(cap.levels("INFO")) == 1


def test_r2_succeeds_when_capacity_free():
    pricing = toy.PricingDependency(capacity=4, latency_s=0.0)
    cap = Capture()
    assert toy.handle_checkout(pricing, 3, cap) is True
    assert pricing.attempts == 1 and not cap.levels("ERROR")


# ---------------------------------------------------------------- r3 fd leak
_R3_CHILD = r"""
import importlib.util, resource, sys
spec = importlib.util.spec_from_file_location("t", sys.argv[1])
toy = importlib.util.module_from_spec(spec); spec.loader.exec_module(toy)
soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
resource.setrlimit(resource.RLIMIT_NOFILE, (64, hard))
lines = []
ok = sum(toy.handle_report(i, sys.argv[2], lambda lv, m: lines.append((lv, m))) for i in range(1, 101))
errs = [m for lv, m in lines if lv == "ERROR"]
print(ok, len(toy.RECENT), len(errs))
print(errs[0] if errs else "")
"""


def test_r3_unclosed_files_hit_emfile(tmp_path):
    out = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            _R3_CHILD,
            str(HERE / "toy_service.py"),
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout.splitlines()
    ok, recent, errs = map(int, out[0].split())
    assert 0 < ok < 64 and recent == ok and errs == 100 - ok
    assert "[Errno 24]" in out[1] and "failed to write report" in out[1]


def test_r3_writes_report_when_fds_available(tmp_path):
    cap = Capture()
    assert toy.handle_report(1, str(tmp_path), cap) is True
    assert (tmp_path / "rp-1.json").exists()
    assert "201" in cap.levels("INFO")[0]
