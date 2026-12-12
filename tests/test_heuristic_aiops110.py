"""AIOPS-110 — heurística do modo --no-llm: deadlock, retry storm e fd leak.

Unit, sem rede, sem LLM. Os casos do 108/109 vêm de ``tests/fixtures/aiops_110/``.
São fixtures RECONSTRUÍDAS (não são o export bruto do Loki, que não existe), com as
strings exatas que os bugs emitiram; ver SOURCES.txt. Os casos genéricos usam outra redação e outros serviços, para a
regra não casar o serviço de brinquedo.
"""

from __future__ import annotations

import datetime
import io
import json
import re
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from agents.diagnoser import DiagnosisAgent
from data.models import LogEntry
from pipeline.aggregator import Aggregator

FIXTURES = Path(__file__).parent / "fixtures" / "aiops_110"
T0 = datetime.datetime(2026, 12, 11, 21, 40, 0, tzinfo=datetime.timezone.utc)

DEADLOCK = ("deadlock", "lock contention")
RETRY_STORM = ("retry storm",)
FD_LEAK = ("file descriptor", "too many open files")
NEW_FAMILIES = DEADLOCK + RETRY_STORM + FD_LEAK
GENERIC = ("multiple errors", "unknown fault", "timeouts detected")


def _entries(rows: list[tuple[str, str, str]]) -> list[LogEntry]:
    return [
        LogEntry(
            timestamp=T0 + datetime.timedelta(milliseconds=100 * i),
            level=lvl,
            service=svc,
            message=msg,
        )
        for i, (lvl, svc, msg) in enumerate(rows)
    ]


def _load(name: str) -> list[LogEntry]:
    rows = []
    for line in (FIXTURES / name).read_text().splitlines():
        d = json.loads(line)
        rows.append((d["level"], d["service"], d["msg"]))
    return _entries(rows)


def _diagnose(logs: list[LogEntry]) -> dict:
    with redirect_stdout(io.StringIO()):
        report = Aggregator().process(logs, [], [])
    return DiagnosisAgent().heuristic_diagnosis(report)


def _has(cause: str, words: tuple[str, ...]) -> bool:
    c = cause.lower()
    return any(w in c for w in words)


def _rows(svc: str, n_info: int, errors: list[tuple[str, str]]):
    rows = [
        ("INFO", svc, f"handled request {i} ok in {10 + i}ms") for i in range(n_info)
    ]
    rows += [(lvl, svc, msg) for lvl, msg in errors]
    return rows


# ---------------------- AIOPS-109, fixtures reconstruídas (strings dos bugs)
@pytest.mark.unit
class TestAiops109Reconstructed:
    def test_r1_deadlock(self) -> None:
        d = _diagnose(_load("aiops109_r1_deadlock.jsonl"))
        assert _has(d["root_cause"], DEADLOCK), d["root_cause"]
        assert "toy-ledger" in d["root_cause"]
        assert d["affected_services"][0] == "toy-ledger"
        # deadlock composto (timeout esperando fila, sem palavra "lock"): low
        assert d["confidence"] == "low"

    def test_r2_retry_storm(self) -> None:
        d = _diagnose(_load("aiops109_r2_retry_storm.jsonl"))
        assert _has(d["root_cause"], RETRY_STORM), d["root_cause"]
        assert "toy-checkout" in d["root_cause"]
        assert d["affected_services"][0] == "toy-checkout"
        assert d["confidence"] == "medium"
        assert d["evidence"], "retry storm precisa citar evidência"

    def test_r3_fd_leak(self) -> None:
        d = _diagnose(_load("aiops109_r3_fd_leak.jsonl"))
        assert _has(d["root_cause"], FD_LEAK), d["root_cause"]
        assert "toy-reports" in d["root_cause"]
        assert d["affected_services"][0] == "toy-reports"
        assert d["confidence"] == "medium"
        assert d["evidence"], "fd leak precisa citar evidência"


# --------------- regressão: AIOPS-108, fixtures reconstruídas (strings dos bugs)
@pytest.mark.unit
class TestAiops108Regression:
    """Mesmo texto de causa e mesma confiança que os rascunhos do 108."""

    def test_r1_pool(self) -> None:
        d = _diagnose(_load("aiops108_r1_pool.jsonl"))
        assert d["root_cause"] == (
            "Connection pool exhaustion in toy-orders due to config change "
            "(max_connections reduced)"
        )
        assert d["confidence"] == "medium"

    def test_r2_memory(self) -> None:
        d = _diagnose(_load("aiops108_r2_memory.jsonl"))
        assert d["root_cause"] == (
            "Memory leak (OOM/heap exhaustion) with unclosed connections "
            "detected in toy-catalog"
        )
        assert d["confidence"] == "medium"

    def test_r3_schema(self) -> None:
        d = _diagnose(_load("aiops108_r3_schema.jsonl"))
        assert d["root_cause"] == (
            "Data corruption or serialization/schema error detected in toy-billing"
        )
        assert d["confidence"] == "low"


# ------------------------------------------- casos genéricos (outra redação)
@pytest.mark.unit
class TestGenericWording:
    def test_mysql_lock_wait_timeout(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "orders-api",
                    10,
                    [
                        (
                            "ERROR",
                            f"SQLSTATE[HY000]: General error: 1205 Lock wait timeout "
                            f"exceeded; try restarting transaction (order {i})",
                        )
                        for i in range(12)
                    ],
                )
            )
        )
        assert _has(d["root_cause"], DEADLOCK), d["root_cause"]
        assert "orders-api" in d["root_cause"]

    def test_postgres_deadlock_detected(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "inventory-worker",
                    10,
                    [
                        (
                            "ERROR",
                            f"ERROR: deadlock detected DETAIL: Process {4000 + i} waits "
                            f"for ShareLock on transaction {9000 + i}",
                        )
                        for i in range(8)
                    ],
                )
            )
        )
        assert _has(d["root_cause"], DEADLOCK), d["root_cause"]
        assert "inventory-worker" in d["root_cause"]

    def test_http_429_retries(self) -> None:
        errors = []
        for i in range(8):
            for k in range(2, 7):
                errors.append(
                    (
                        "WARN",
                        f"HTTP 429 Too Many Requests from inventory-api, retry {k} of 6",
                    )
                )
            errors.append(
                ("ERROR", f"order sync job {i} gave up after 6 retries (status 429)")
            )
        d = _diagnose(_entries(_rows("sync-service", 10, errors)))
        assert _has(d["root_cause"], RETRY_STORM), d["root_cause"]
        assert "sync-service" in d["root_cause"]

    def test_go_accept_emfile(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "gateway",
                    10,
                    [
                        (
                            "ERROR",
                            f"http: Accept error: accept tcp [::]:8080: accept4: too "
                            f"many open files; retrying in {5 * (i + 1)}ms",
                        )
                        for i in range(10)
                    ],
                )
            )
        )
        assert _has(d["root_cause"], FD_LEAK), d["root_cause"]
        assert "gateway" in d["root_cause"]

    def test_composite_deadlock_worker_backlog(self) -> None:
        """P1-1: deadlock composto com outra redação (sem a palavra lock)."""
        d = _diagnose(
            _entries(
                _rows(
                    "batch-runner",
                    10,
                    [
                        (
                            "ERROR",
                            f"job {i} timed out after 30s waiting for worker "
                            f"(backlog={100 + i})",
                        )
                        for i in range(10)
                    ],
                )
            )
        )
        assert _has(d["root_cause"], DEADLOCK), d["root_cause"]
        assert "batch-runner" in d["root_cause"]
        assert d["confidence"] == "low"

    def test_composite_deadlock_free_worker_pending(self) -> None:
        """P1-1: "a free worker thread" + "N tasks pending" (redação de executor)."""
        d = _diagnose(
            _entries(
                _rows(
                    "render-svc",
                    10,
                    [
                        (
                            "ERROR",
                            f"Timeout waiting for a free worker thread after 15s; "
                            f"{80 + i} tasks pending in executor",
                        )
                        for i in range(10)
                    ],
                )
            )
        )
        assert _has(d["root_cause"], DEADLOCK), d["root_cause"]
        assert "render-svc" in d["root_cause"]
        assert d["confidence"] == "low"

    def test_storm_with_high_delay_wording_still_storm(self) -> None:
        """ "high delay" não é backoff: não pode excluir o storm."""
        errors = []
        for i in range(6):
            for k in range(2, 6):
                errors.append(
                    (
                        "WARN",
                        f"quote-api returned 503 (high delay), retrying attempt {k}/5",
                    )
                )
            errors.append(
                ("ERROR", f"quote {i} failed after 5 attempts (last status 503)")
            )
        d = _diagnose(_entries(_rows("pricing-edge", 10, errors)))
        assert _has(d["root_cause"], RETRY_STORM), d["root_cause"]

    def test_node_emfile(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "uploader",
                    10,
                    [
                        (
                            "ERROR",
                            f"Error: EMFILE: open '/data/uploads/{i}.bin' failed",
                        )
                        for i in range(10)
                    ],
                )
            )
        )
        assert _has(d["root_cause"], FD_LEAK), d["root_cause"]
        assert "uploader" in d["root_cause"]


# ------------------------------------------- negativos (parecidos, não são)
@pytest.mark.unit
class TestNegatives:
    def test_network_timeout_is_not_deadlock(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "payments-api",
                    10,
                    [
                        (
                            "ERROR",
                            f"upstream request timeout connecting to db-host:5432 "
                            f"after 30s (request {i})",
                        )
                        for i in range(10)
                    ]
                    + [
                        (
                            "ERROR",
                            f"read timeout after 30s from payments-gw (request {i})",
                        )
                        for i in range(10)
                    ],
                )
            )
        )
        assert not _has(d["root_cause"], NEW_FAMILIES), d["root_cause"]
        assert d["confidence"] == "low"  # causa genérica não sobe confiança

    def test_queue_timeout_with_network_is_not_deadlock(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "api",
                    10,
                    [
                        (
                            "ERROR",
                            f"socket timed out waiting for response from upstream "
                            f"(queue depth={i})",
                        )
                        for i in range(10)
                    ],
                )
            )
        )
        assert not _has(d["root_cause"], DEADLOCK), d["root_cause"]

    def test_single_retry_with_backoff_is_not_storm(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "search-api",
                    20,
                    [
                        (
                            "WARN",
                            "503 from search-backend, retrying in 2s (attempt 1/3, "
                            "exponential backoff)",
                        ),
                        ("ERROR", "search request 7 failed: 503 Service Unavailable"),
                    ],
                )
            )
        )
        assert not _has(d["root_cause"], RETRY_STORM), d["root_cause"]

    def test_plain_503_without_retry_is_not_storm(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "web",
                    10,
                    [
                        ("ERROR", f"Upstream catalog returned 503 after {100 + i}ms")
                        for i in range(10)
                    ],
                )
            )
        )
        assert not _has(d["root_cause"], RETRY_STORM), d["root_cause"]

    def test_many_503_with_backoff_is_not_storm(self) -> None:
        """P2-1: >= 10 linhas de 503 COM backoff no incidente não é storm."""
        errors = []
        for i in range(12):
            for k in range(1, 4):
                errors.append(
                    (
                        "WARN",
                        f"503 from inventory, retrying in {200 * 2**k}ms (attempt "
                        f"{k}/5, exponential backoff with jitter)",
                    )
                )
            errors.append(
                ("ERROR", f"sync {i} failed after 5 attempts (last status 503)")
            )
        d = _diagnose(_entries(_rows("stock-sync", 20, errors)))
        assert not _has(d["root_cause"], RETRY_STORM), d["root_cause"]

    def test_503_no_retry_is_not_storm(self) -> None:
        """P2-2: "no retry" é negação, não retry."""
        d = _diagnose(
            _entries(
                _rows(
                    "notify",
                    10,
                    [
                        ("ERROR", f"push {i} rejected by provider: 503, no retry")
                        for i in range(12)
                    ],
                )
            )
        )
        assert not _has(d["root_cause"], RETRY_STORM), d["root_cause"]

    def test_503_single_attempt_is_not_storm(self) -> None:
        """P2-2: "after 1 attempt" não é retry repetido (N >= 3)."""
        d = _diagnose(
            _entries(
                _rows(
                    "mailer",
                    10,
                    [
                        ("ERROR", f"send {i} failed after 1 attempt (status 503)")
                        for i in range(12)
                    ],
                )
            )
        )
        assert not _has(d["root_cause"], RETRY_STORM), d["root_cause"]

    def test_503_two_attempts_is_not_storm(self) -> None:
        """P2-2: N < 3 tentativas por requisição não é storm."""
        d = _diagnose(
            _entries(
                _rows(
                    "geo",
                    10,
                    [
                        ("ERROR", f"lookup {i} failed after 2 attempts (status 503)")
                        for i in range(12)
                    ],
                )
            )
        )
        assert not _has(d["root_cause"], RETRY_STORM), d["root_cause"]

    def test_block_and_clock_timeout_are_not_deadlock(self) -> None:
        """P2-3: "block timeout" / "clock timeout" não são "lock timeout"."""
        d = _diagnose(
            _entries(
                _rows(
                    "storage",
                    10,
                    [
                        ("ERROR", f"block timeout while reading chunk {i} from disk")
                        for i in range(8)
                    ]
                    + [
                        ("ERROR", f"ntp clock timeout on sync round {i}")
                        for i in range(8)
                    ],
                )
            )
        )
        assert not _has(d["root_cause"], DEADLOCK), d["root_cause"]

    def test_nofile_config_line_is_not_fd_leak(self) -> None:
        """P2-3: "nofile" sem contexto de limite atingido não basta."""
        rows = [("WARN", "loader", "startup: ulimit nofile=1024 configured")] * 5
        rows += [
            ("ERROR", "loader", f"batch {i} failed: invalid header in csv")
            for i in range(8)
        ]
        d = _diagnose(_entries(rows))
        assert not _has(d["root_cause"], FD_LEAK), d["root_cause"]

    def test_file_not_found_is_not_fd_leak(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "reporter",
                    10,
                    [
                        (
                            "ERROR",
                            f"failed to open file '/data/r{i}.csv': [Errno 2] No such "
                            "file or directory",
                        )
                        for i in range(6)
                    ]
                    + [
                        (
                            "ERROR",
                            f"failed to open file '/data/s{i}.csv': [Errno 13] "
                            "Permission denied",
                        )
                        for i in range(6)
                    ],
                )
            )
        )
        assert not _has(d["root_cause"], FD_LEAK), d["root_cause"]

    def test_lock_acquired_info_is_not_deadlock(self) -> None:
        rows = [("INFO", "scheduler", f"acquired lock for job {i}") for i in range(10)]
        rows += [
            ("ERROR", "scheduler", f"job {i} failed: invalid cron expression")
            for i in range(6)
        ]
        d = _diagnose(_entries(rows))
        assert not _has(d["root_cause"], DEADLOCK), d["root_cause"]


# --------------------------------------------- confiança (ponto do AIOPS-109)
@pytest.mark.unit
class TestConfidenceNotRaisedForGenericCause:
    def test_timeout_only_keeps_low(self) -> None:
        d = _diagnose(
            _entries(
                _rows(
                    "billing",
                    10,
                    [
                        ("ERROR", f"request {i} timed out after 5s calling ledger-gw")
                        for i in range(10)
                    ],
                )
            )
        )
        assert _has(d["root_cause"], GENERIC), d["root_cause"]
        assert d["confidence"] == "low"
        assert any("timeout" in e.lower() for e in d["evidence"])

    def test_generic_cause_never_medium(self) -> None:
        for name in (
            "aiops109_r1_deadlock.jsonl",
            "aiops109_r2_retry_storm.jsonl",
            "aiops109_r3_fd_leak.jsonl",
            "aiops108_r1_pool.jsonl",
            "aiops108_r2_memory.jsonl",
            "aiops108_r3_schema.jsonl",
        ):
            d = _diagnose(_load(name))
            if _has(d["root_cause"], GENERIC):
                assert d["confidence"] == "low", (name, d)


# --------------------------------------------------- regras não são de toy
@pytest.mark.unit
def test_rules_do_not_hardcode_toy_strings() -> None:
    import inspect

    import agents.diagnoser as mod

    hits = _toy_tokens(inspect.getsource(mod))
    assert not hits, f"regra casa string de brinquedo: {hits!r}"


# Prefixos de id do brinquedo só contam seguidos de dígito, \d, <*>, { ou N.
_TOY_RE = re.compile(
    r"\btoy[-_]|\bledger\b|\bcheckout\b|\b(?:rp|tx|co)-(?:\d|\\d|<|\{|n\b)",
    re.IGNORECASE,
)


def _toy_tokens(src: str) -> list[str]:
    return _TOY_RE.findall(src)


@pytest.mark.unit
def test_toy_scan_ignores_ordinary_words() -> None:
    assert _toy_tokens("co-located pods; co-owner; tx-power; rp-ish") == []
    assert _toy_tokens(r'r"co-\d+"') and _toy_tokens("tx-42") and _toy_tokens("toy-x")
