"""Telemetry fixtures for the webhook pipeline (AIOPS-100 PoC).

SIMULATED TELEMETRY. A Grafana/PagerDuty webhook carries alert metadata, not
log/metric/trace series. Until a real telemetry fetcher exists, the webhook
pipeline picks one of the registered *simulated* scenarios (data/registry.py)
for the alert. Nothing here reads production data.

Resolution order:
1. Alert label ``aiops_scenario`` (explicit scenario name, e.g.
   ``payment-pool-exhaustion``) — used by the local Grafana PoC.
2. Service -> scenario map (``_SERVICE_SCENARIOS``).
3. Fallback: ``payment-pool-exhaustion`` seed 42 — the previous fixed
   behaviour (``data.sample_incident.create_incident``).

The seed comes from label ``aiops_fixture_seed`` when present; otherwise it is
derived from the alert title so distinct alerts get distinct (but
reproducible) telemetry variations.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import structlog

from data.models import SimulatedIncident
from domain.alert import NormalizedAlert

log = structlog.get_logger()

DEFAULT_SCENARIO = "payment-pool-exhaustion"
DEFAULT_SEED = 42

# Service -> simulated scenario. Only services that exist in the fixtures.
_SERVICE_SCENARIOS: dict[str, str] = {
    "payment-svc": "payment-pool-exhaustion",
    "api-server": "memory-leak",
}


@dataclass(frozen=True)
class TelemetryFixture:
    """Simulated telemetry chosen for one alert."""

    incident: SimulatedIncident
    scenario: str
    seed: int
    reason: str

    @property
    def source_label(self) -> str:
        return f"simulated-fixture:{self.scenario}:seed={self.seed}"


def _seed_for(alert: NormalizedAlert) -> int:
    raw = (alert.tags or {}).get("aiops_fixture_seed")
    if raw is not None:
        try:
            return int(raw)
        except ValueError:
            log.warning(
                "telemetry_fixture.invalid_seed_label",
                aiops_fixture_seed=raw,
                fallback="seed derived from alert title",
            )
    digest = hashlib.sha256((alert.title or "").encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 10_000


def resolve_telemetry(alert: NormalizedAlert) -> TelemetryFixture:
    """Pick the simulated scenario + seed for ``alert`` and generate it."""
    import data.sample_incident  # noqa: F401 — registers the scenarios
    from data.registry import get_scenario, list_scenarios

    tags = alert.tags or {}
    scenario = tags.get("aiops_scenario")
    if scenario and scenario in list_scenarios():
        reason = "label aiops_scenario"
        seed = _seed_for(alert)
    elif alert.service in _SERVICE_SCENARIOS:
        scenario = _SERVICE_SCENARIOS[alert.service]
        reason = f"service map ({alert.service})"
        seed = _seed_for(alert)
    else:
        scenario = DEFAULT_SCENARIO
        reason = "default (legacy fixed sample)"
        seed = DEFAULT_SEED

    incident = get_scenario(scenario)(seed)
    return TelemetryFixture(
        incident=incident, scenario=scenario, seed=seed, reason=reason
    )
