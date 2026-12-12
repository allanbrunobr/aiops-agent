"""AIOPS-112 — veto de backoff por fonte, N >= 3 por tentativas feitas, mitigator.

Unit, sem rede, sem LLM. A fixture real é o export bruto do Loki do AIOPS-111
(r2: 429 com Retry-After ignorado), copiado para ``tests/fixtures/aiops_112/``.
Os casos genéricos usam serviços e redações novos, para a regra não casar o
serviço de brinquedo.
"""

from __future__ import annotations

import datetime
import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from agents.diagnoser import DiagnosisAgent
from agents.mitigator import MitigationAgent
from data.models import LogEntry
from pipeline.aggregator import Aggregator
from safety.pre_validator import ApprovalStatus, PreExecutionValidator

FIXTURES = Path(__file__).parent / "fixtures" / "aiops_112"
T0 = datetime.datetime(2026, 12, 12, 10, 0, 0, tzinfo=datetime.timezone.utc)

RETRY_STORM = ("retry storm",)


def _entries(rows: list[tuple[str, str, str]]) -> list[LogEntry]:
    return [
        LogEntry(
            timestamp=T0 + datetime.timedelta(milliseconds=50 * i),
            level=lvl,
            service=svc,
            message=msg,
        )
        for i, (lvl, svc, msg) in enumerate(rows)
    ]


def _load_loki(name: str) -> list[LogEntry]:
    """Export do Loki: {"ts": ns, "stream": {...}, "line": "<json do serviço>"}."""
    out = []
    for raw in (FIXTURES / name).read_text().splitlines():
        d = json.loads(raw)
        m = json.loads(d["line"])
        ts = datetime.datetime.fromtimestamp(
            int(d["ts"]) / 1e9, tz=datetime.timezone.utc
        )
        out.append(
            LogEntry(
                timestamp=ts, level=m["level"], service=m["service"], message=m["msg"]
            )
        )
    return out


def _diagnose(logs: list[LogEntry]) -> dict:
    with redirect_stdout(io.StringIO()):
        report = Aggregator().process(logs, [], [])
    return DiagnosisAgent().heuristic_diagnosis(report)


def _is_storm(d: dict) -> bool:
    return any(w in d["root_cause"].lower() for w in RETRY_STORM)


def _info(svc: str, n: int) -> list[tuple[str, str, str]]:
    return [("INFO", svc, f"handled request {i} ok in {10 + i}ms") for i in range(n)]


# ------------------------------------------------ helpers (nível de função)
@pytest.mark.unit
class TestRetryCountHelpers:
    def test_attempt_1_of_5_is_one_attempt(self) -> None:
        from agents.diagnoser import _retry_signal

        assert not _retry_signal("503 from fx-api (attempt 1/5)")
        assert not _retry_signal("503 from fx-api, retry 1 of 5")

    def test_attempt_3_of_5_counts(self) -> None:
        from agents.diagnoser import _retry_signal

        assert _retry_signal("503 from fx-api, retrying attempt 3/5")
        assert _retry_signal("429 from fx-api, retry 3 of 5")

    def test_after_n_attempts_counts_n(self) -> None:
        from agents.diagnoser import _retry_signal

        assert _retry_signal("job failed after 4 attempts (status 503)")
        assert not _retry_signal("job failed after 2 attempts (status 503)")

    def test_largest_k_observed_wins(self) -> None:
        from agents.diagnoser import _retry_signal

        text = "503, retry attempt 1/5 503, retry attempt 2/5 503, retry attempt 3/5"
        assert _retry_signal(text)


@pytest.mark.unit
class TestBackoffHelper:
    @pytest.mark.parametrize(
        "text",
        [
            "503 from rates-api, retrying in 0ms",
            "429, sleeping 0ms before next retry",
            "429, retrying (backoff=0ms)",
            "429 too many requests (retry after 30s), retrying now",
            "429 too many requests, retry-after: 30, retrying",
            "503 overloaded, retrying without backoff",
            "503 overloaded, retrying, no jitter",
        ],
    )
    def test_not_client_backoff(self, text: str) -> None:
        from agents.diagnoser import _has_backoff

        assert not _has_backoff(text.lower()), text

    @pytest.mark.parametrize(
        "text",
        [
            "503 from rates-api, retrying in 2s",
            "503, retrying after 1.5s",
            "429, sleeping 250ms before next retry",
            "503, exponential backoff with jitter",
            "honoring retry-after, retrying in 30s",
            "retry delay=400ms",
        ],
    )
    def test_client_backoff(self, text: str) -> None:
        from agents.diagnoser import _has_backoff

        assert _has_backoff(text.lower()), text


# -------------------------------------------------------------- positivos
@pytest.mark.unit
class TestStormDespiteFakeBackoff:
    def test_429_retry_after_ignored_is_storm(self) -> None:
        """Retry-After do 429 é a dica do servidor, não backoff do cliente."""
        rows = _info("restock-svc", 20)
        for i in range(8):
            for k in range(2, 7):
                rows.append(
                    (
                        "WARN",
                        "restock-svc",
                        f"inventory-api answered 429 Too Many Requests (retry after "
                        f"30s); retrying attempt {k}/6",
                    )
                )
            rows.append(
                (
                    "ERROR",
                    "restock-svc",
                    f"reorder {i} failed after 6 attempts: 429, Retry-After: 30",
                )
            )
        d = _diagnose(_entries(rows))
        assert _is_storm(d), d["root_cause"]
        assert "restock-svc" in d["root_cause"]
        assert d["confidence"] == "medium"

    def test_retrying_in_0ms_x10_is_storm(self) -> None:
        """Retry imediato ("in 0ms") não é backoff."""
        rows = _info("quote-edge", 20)
        rows += [
            (
                "WARN",
                "quote-edge",
                f"rates-api returned 503 for quote {i}, retrying in 0ms",
            )
            for i in range(10)
        ]
        rows += [
            (
                "ERROR",
                "quote-edge",
                f"quote {i} failed: rates-api 503 Service Unavailable",
            )
            for i in range(4)
        ]
        d = _diagnose(_entries(rows))
        assert _is_storm(d), d["root_cause"]
        assert "quote-edge" in d["root_cause"]

    def test_sleeping_0ms_and_backoff_0_is_storm(self) -> None:
        rows = _info("feed-sync", 20)
        rows += [
            (
                "WARN",
                "feed-sync",
                f"page {i}: 429 Too Many Requests, retrying (backoff=0ms, sleeping 0ms)",
            )
            for i in range(12)
        ]
        rows += [("ERROR", "feed-sync", f"page {i} dropped: 429") for i in range(3)]
        d = _diagnose(_entries(rows))
        assert _is_storm(d), d["root_cause"]


# ------------------------------------------------------------ veto por fonte
def _client_with_backoff(svc: str, n: int) -> list[tuple[str, str, str]]:
    """Cliente bem-comportado: muitos ERRORs, mas com backoff real."""
    rows = []
    for i in range(n):
        for k in range(1, 4):
            rows.append(
                (
                    "WARN",
                    svc,
                    f"tax-api 503, retrying in {200 * 2**k}ms (attempt {k}/4, "
                    "exponential backoff)",
                )
            )
        rows.append(
            ("ERROR", svc, f"invoice {i} not issued: tax-api 503 after 4 attempts")
        )
    return rows


def _client_without_backoff(svc: str, n: int) -> list[tuple[str, str, str]]:
    rows = []
    for i in range(n):
        for k in range(2, 6):
            rows.append(
                (
                    "WARN",
                    svc,
                    f"catalog-api GET /items -> 429 Too Many Requests, retry {k} of 5",
                )
            )
        rows.append(("ERROR", svc, f"item page {i} failed: catalog-api 429"))
    return rows


@pytest.mark.unit
class TestPerSourceVeto:
    def test_backoff_in_one_client_does_not_hide_storm_in_other(self) -> None:
        rows = _info("billing-worker", 10) + _info("feed-poller", 10)
        rows += _client_with_backoff("billing-worker", 12)  # 12 ERRORs: primary
        rows += _client_without_backoff("feed-poller", 5)  # 5 ERRORs, 20 retries
        d = _diagnose(_entries(rows))
        assert _is_storm(d), d["root_cause"]
        assert "feed-poller" in d["root_cause"]
        assert "billing-worker" not in d["root_cause"]
        assert d["affected_services"][0] == "feed-poller"

    def test_mitigation_targets_storm_source(self) -> None:
        rows = _info("billing-worker", 10) + _info("feed-poller", 10)
        rows += _client_with_backoff("billing-worker", 12)
        rows += _client_without_backoff("feed-poller", 5)
        out = MitigationAgent().propose(_diagnose(_entries(rows)))
        assert out["pattern_matched"] == "retry storm"
        assert "feed-poller" in out["action"].command

    def test_backoff_client_alone_still_vetoes(self) -> None:
        rows = _info("billing-worker", 10) + _client_with_backoff("billing-worker", 12)
        d = _diagnose(_entries(rows))
        assert not _is_storm(d), d["root_cause"]

    def test_loki_r2_real_export_is_storm(self) -> None:
        """Export bruto do 111 (r2): 429, Retry-After ignorado, retry k of 4."""
        d = _diagnose(_load_loki("aiops111_r2_loki.jsonl"))
        assert _is_storm(d), d["root_cause"]
        assert d["confidence"] == "medium"
        svc = d["affected_services"][0]
        assert svc in d["root_cause"]

    def test_loki_r2_plus_other_client_with_backoff(self) -> None:
        """O r2 real continua storm com outro serviço (com backoff) no incidente."""
        logs = _load_loki("aiops111_r2_loki.jsonl")
        storm_svc = logs[0].service
        extra = _entries(_client_with_backoff("billing-worker", 160))
        d = _diagnose(logs + extra)
        assert _is_storm(d), d["root_cause"]
        assert storm_svc in d["root_cause"]
        assert d["affected_services"][0] == storm_svc


# -------------------------------------------------------------- negativos
@pytest.mark.unit
class TestNegatives:
    def test_attempt_1_of_5_alone_is_not_storm(self) -> None:
        """Só a 1ª tentativa aparece: o máximo configurado (5) não conta."""
        rows = _info("fx-cache", 10)
        rows += [
            ("ERROR", "fx-cache", f"rate {i} fetch got 503 from fx-api (attempt 1/5)")
            for i in range(12)
        ]
        d = _diagnose(_entries(rows))
        assert not _is_storm(d), d["root_cause"]

    def test_real_backoff_delay_vetoes(self) -> None:
        rows = _info("geo-proxy", 10)
        for i in range(12):
            for k in range(1, 6):
                rows.append(
                    (
                        "WARN",
                        "geo-proxy",
                        f"maps-api 503 for tile {i}, retrying in {100 * k}ms "
                        f"(attempt {k}/5)",
                    )
                )
            rows.append(
                ("ERROR", "geo-proxy", f"tile {i} failed after 5 attempts: 503")
            )
        d = _diagnose(_entries(rows))
        assert not _is_storm(d), d["root_cause"]

    def test_client_honoring_retry_after_vetoes(self) -> None:
        rows = _info("ads-sync", 10)
        for i in range(12):
            for k in range(1, 5):
                rows.append(
                    (
                        "WARN",
                        "ads-sync",
                        f"campaign-api 429 Too Many Requests, honoring Retry-After, "
                        f"retrying in 30s (attempt {k}/4)",
                    )
                )
        d = _diagnose(_entries(rows))
        assert not _is_storm(d), d["root_cause"]

    def test_server_retry_after_hint_alone_is_not_storm(self) -> None:
        """Só a dica do servidor, nenhuma retentativa do cliente."""
        rows = _info("export-api", 10)
        rows += [
            (
                "ERROR",
                "export-api",
                f"export {i} rejected: 429 Too Many Requests, retry after 30s",
            )
            for i in range(12)
        ]
        d = _diagnose(_entries(rows))
        assert not _is_storm(d), d["root_cause"]


# --------------------------------------------------------------- mitigator
COMPOSITE_DEADLOCK = (
    "Deadlock or lock contention in batch-runner (requests time out waiting on "
    "an internal lock/queue with no progress)"
)
STRONG_DEADLOCK = (
    "Deadlock or lock contention in batch-runner (lock waits / deadlock reported "
    "by the lock manager)"
)
STORM = (
    "Retry storm in batch-runner: retries without backoff amplify load on an "
    "overloaded dependency (503/429)"
)
FD = (
    "File descriptor leak (EMFILE / Too many open files) in batch-runner: files "
    "or sockets opened and not closed until the nofile limit"
)


def _propose(cause: str, confidence: str = "medium") -> dict:
    return MitigationAgent().propose(
        {
            "root_cause": cause,
            "affected_services": ["batch-runner"],
            "confidence": confidence,
        }
    )


@pytest.mark.unit
class TestMitigatorNewFamilies:
    def test_composite_deadlock_low_is_deadlock_not_schema(self) -> None:
        out = _propose(COMPOSITE_DEADLOCK, "low")
        assert out["pattern_matched"] == "deadlock"
        desc = out["action"].description.lower()
        assert "schema" not in desc
        assert "lock" in desc
        assert out["action"].command == (
            "kubectl rollout restart deployment/batch-runner"
        )

    def test_strong_deadlock_is_deadlock_not_rollback(self) -> None:
        out = _propose(STRONG_DEADLOCK)
        assert out["pattern_matched"] == "deadlock"
        assert "rollout undo" not in out["action"].command

    def test_retry_storm_does_not_scale_or_restart(self) -> None:
        out = _propose(STORM)
        assert out["pattern_matched"] == "retry storm"
        cmd = out["action"].command
        for bad in ("scale", "restart", "rollout undo"):
            assert bad not in cmd, cmd
        assert cmd.startswith("kubectl logs ")
        desc = out["action"].description.lower()
        assert "backoff" in desc and "retry-after" in desc

    def test_fd_leak_restarts(self) -> None:
        out = _propose(FD)
        assert out["pattern_matched"] == "file descriptor"
        assert out["action"].command == (
            "kubectl rollout restart deployment/batch-runner"
        )
        assert "rollout undo" not in out["action"].command

    @pytest.mark.parametrize("cause", [COMPOSITE_DEADLOCK, STORM, FD])
    def test_new_actions_pass_the_gate(self, cause: str) -> None:
        out = _propose(cause)
        r = PreExecutionValidator().validate(
            out["action"],
            {"confidence": "medium", "affected_services": ["batch-runner"]},
        )
        assert r.approval_status != ApprovalStatus.BLOCKED


@pytest.mark.unit
class TestMitigatorPriorityUnchanged:
    @pytest.mark.parametrize(
        ("cause", "confidence", "pattern"),
        [
            ("Connection pool exhaustion in x-svc", "medium", "connection pool"),
            ("High CPU saturation in x-svc", "medium", "cpu"),
            ("Memory leak (OOM/heap exhaustion) in x-svc", "medium", "memory"),
            ("Timeouts detected in x-svc (cause not identified)", "low", "timeout"),
            ("Request timeout caused by a deadlock in x-svc", "medium", "timeout"),
            (
                "Data corruption or serialization/schema error in x-svc",
                "low",
                "unknown",
            ),
            ("Something odd in x-svc", "medium", "default"),
        ],
    )
    def test_existing_patterns(self, cause: str, confidence: str, pattern: str) -> None:
        out = MitigationAgent().propose(
            {
                "root_cause": cause,
                "affected_services": ["x-svc"],
                "confidence": confidence,
            }
        )
        assert out["pattern_matched"] == pattern
