"""Modulo de configuracao centralizada com Pydantic Settings v2.

Carrega configuracao de YAML (config/defaults.yaml) com override por
variaveis de ambiente (prefixo AIOPS_, delimitador __).

Substitui o antigo config.py (stdlib tomllib) por Pydantic Settings
com validacao de tipos, imutabilidade e hierarquia de fontes.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)


class ThresholdsConfig(BaseModel):
    """Thresholds de analise — migrados de config.py ThresholdConfig."""

    model_config = ConfigDict(frozen=True)

    sigma_threshold: float = 3.0
    baseline_ratio: float = 0.5
    percentile_threshold: float = 95.0
    max_hops: int = 3
    regression_threshold: float = (
        -5.0
    )  # STRATUS paper — do NOT change without justification
    error_threshold: int = 50
    detection_sigma_threshold: float = 3.0

    @field_validator("sigma_threshold", "detection_sigma_threshold")
    @classmethod
    def must_be_positive(cls, v: float) -> float:
        """Sigma thresholds devem ser positivos."""
        if v <= 0:
            raise ValueError(f"Must be > 0, got {v}")
        return v

    @field_validator("regression_threshold")
    @classmethod
    def must_be_non_positive(cls, v: float) -> float:
        """regression_threshold deve ser <= 0 (design STRATUS paper)."""
        if v > 0:
            raise ValueError(
                f"regression_threshold must be <= 0 (STRATUS design), got {v}"
            )
        return v


class MonitorConfig(BaseModel):
    """Vigia Barato (VB2): loop contínuo sem LLM."""

    model_config = ConfigDict(frozen=True)

    interval_seconds: float = Field(default=60.0, gt=0)
    ewma_threshold: float = 0.90  # limiar-alvo do ETA (unidade da métrica)
    escalate_eta_minutes: float = Field(default=30.0, gt=0)
    # MM1: correlação multi-métrica (opt-in; OFF = comportamento anterior)
    correlation_enabled: bool = False
    correlation_min_strength: float = Field(default=0.6, ge=0, le=1)
    correlation_min_metrics: int = Field(default=2, ge=2)


class SafetyConfig(BaseModel):
    """Configuracao de seguranca do pipeline."""

    model_config = ConfigDict(frozen=True)

    blast_radius_limit: int = 5
    require_human_approval: bool = True


class BlueprintConfig(BaseModel):
    """Configuracao do Blueprint Engine — motor de orquestracao do pipeline."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = True
    pipeline_timeout_seconds: int = 90  # NFR1 — timeout global do pipeline
    max_llm_calls: int = 15  # NFR6 — limite de chamadas LLM por run


class WebhookConfig(BaseModel):
    """Servidor webhook (interfaces/http/webhook).

    F5-3: os campos operacionais eram lidos via ``getattr(config.webhook, ...,
    default)`` e não existiam no modelo nem no YAML — o fallback era SEMPRE
    usado e qualquer valor no YAML era descartado por ``extra="ignore"``.
    """

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 47890
    requests_per_minute: int = 120  # por processo, inclusive pedidos sem autenticação
    max_payload_bytes: int = 1_048_576  # acima disso o webhook responde 413
    dedup_window_seconds: int = 300  # janela de dedup por fingerprint do alerta
    max_concurrent_pipelines: int = 3  # PipelineRunner: execuções simultâneas
    max_queued_alerts: int = 10  # PipelineRunner: fila antes de 503

    @field_validator(
        "max_payload_bytes", "max_concurrent_pipelines", "requests_per_minute"
    )
    @classmethod
    def positive(cls, v: int) -> int:
        """Must be > 0."""
        if v <= 0:
            raise ValueError("must be > 0")
        return v

    @field_validator("dedup_window_seconds", "max_queued_alerts")
    @classmethod
    def non_negative(cls, v: int) -> int:
        """Must be >= 0 (0 disables dedup / queueing)."""
        if v < 0:
            raise ValueError("must be >= 0")
        return v


class SlackConfig(BaseModel):
    """Configuracao do notificador Slack — Story 3.1 + 3.6."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    channel: str = ""
    max_retries: int = 3
    initial_backoff_s: float = 1.0
    backoff_multiplier: float = 2.0
    fallback_dir: str = "output"
    dry_run: bool = False

    @field_validator("channel")
    @classmethod
    def channel_required_when_enabled(cls, v: str, info: Any) -> str:
        """channel is required when enabled=True."""
        if info.data.get("enabled") and not v:
            raise ValueError("channel is required when Slack is enabled")
        return v

    @field_validator("max_retries")
    @classmethod
    def retries_non_negative(cls, v: int) -> int:
        """max_retries must be >= 0."""
        if v < 0:
            raise ValueError("must be >= 0")
        return v

    @field_validator("initial_backoff_s")
    @classmethod
    def backoff_positive(cls, v: float) -> float:
        """initial_backoff_s must be > 0."""
        if v <= 0:
            raise ValueError("must be > 0")
        return v


class ObservabilityConfig(BaseModel):
    """Configuracao de observabilidade — Story 3.6."""

    model_config = ConfigDict(frozen=True)

    metric_retention_hours: int = 24
    accuracy_tracking_enabled: bool = True

    @field_validator("metric_retention_hours")
    @classmethod
    def retention_positive(cls, v: int) -> int:
        """metric_retention_hours must be >= 1."""
        if v < 1:
            raise ValueError("must be >= 1")
        return v


class OAuthClientConfig(BaseModel):
    """Configuração de um cliente OAuth autorizado.

    secret: segredo do cliente no modo header (X-Client-Secret). Vazio =
    cliente NÃO autentica no modo header (fail-closed, F4-2). Configure via
    YAML ou env AIOPS_MCP__OAUTH__ALLOWED_CLIENTS (JSON).
    """

    model_config = ConfigDict(frozen=True)

    id: str
    scopes: list[str] = []
    secret: str = ""
    # SHA-256 (hex) do segredo do cliente p/ autenticação no /auth/authorize.
    # Vazio = cliente não autentica via OAuth. Guarda o hash, nunca o segredo.
    secret_sha256: str = ""


class TrustedIssuerConfig(BaseModel):
    """Configuração de um IdP externo confiável (Phase 2 — OIDC Federation)."""

    model_config = ConfigDict(frozen=True)

    issuer: str  # URL base do IdP (ex: "https://idp.partnera.example.com")
    audience: str  # aud esperado nos tokens deste IdP
    scope_claim: str = "scope"  # nome do claim que contém os scopes


class OAuthConfig(BaseModel):
    """Configuração OAuth 2.1 para o MCP Server.

    Phase 1: jwt_secret + allowed_clients (HS256 simétrico).
    Phase 2: private_key_path + public_key_path + trusted_issuers (RS256 + OIDC federation).
    """

    model_config = ConfigDict(frozen=True)

    jwt_secret: str = ""
    token_ttl: int = 3600
    # Fonte única do claim iss: o AS emite com ele e os resource servers o
    # exigem (pós-revisão #5). Default mantém os tokens locais válidos.
    issuer: str = "aiops-agent"
    # aud dos tokens (SEC-11). Vazio = não emite nem exige.
    audience: str = ""
    allowed_clients: list[OAuthClientConfig] = []
    # JSON {client_id: sha256 hex} fora do repositório; completa secret_sha256
    # dos clientes acima. Env: AIOPS_MCP__OAUTH__CLIENT_SECRETS_FILE.
    client_secrets_file: str = ""

    # Phase 2 — RS256 assimétrico
    private_key_path: str = ""  # caminho para chave privada RSA PEM
    public_key_path: str = ""  # caminho para chave pública RSA PEM
    kid: str = "aiops-rs256-1"  # key ID para o JWK

    # Phase 2 — OIDC Federation
    trusted_issuers: list[TrustedIssuerConfig] = []


_VALID_TRANSPORTS = {"stdio", "sse"}
_KNOWN_TOOLS = {"diagnose_incident", "validate_action", "search_incidents"}


class McpRateLimitsConfig(BaseModel):
    """Limites de taxa por ferramenta MCP (req/min)."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    diagnose: int = 10
    search: int = 60
    # O nome Python não pode ser validate: isso sombreia BaseModel.validate.
    # O YAML continua usando a chave validate.
    validate_limit: int = Field(default=30, alias="validate")


class McpConfig(BaseModel):
    """Configuração do MCP Toolshed."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    transport: str = "sse"
    sse_port: int = 3001
    enabled_tools: list[str] = [
        "diagnose_incident",
        "validate_action",
        "search_incidents",
    ]
    # Validado na carga: um typo (ex.: "oauth2.1") caía em "anonymous" sem
    # checagem de scope (S4/SEC-03). Agora o startup falha.
    auth_method: Literal["header", "oauth21", "federated", "none"] = "header"
    oauth: OAuthConfig = OAuthConfig()
    rate_limits: McpRateLimitsConfig = McpRateLimitsConfig()

    @field_validator("transport")
    @classmethod
    def validate_transport(cls, v: str) -> str:
        if v not in _VALID_TRANSPORTS:
            raise ValueError(f"transport must be 'stdio' or 'sse', got '{v}'")
        return v

    @field_validator("enabled_tools")
    @classmethod
    def validate_tools(cls, v: list[str]) -> list[str]:
        unknown = set(v) - _KNOWN_TOOLS
        if unknown:
            raise ValueError(f"Unknown MCP tools: {unknown}")
        return v


class NotificationsConfig(BaseModel):
    """Configuracao de notificacoes — Story 3.6."""

    model_config = ConfigDict(frozen=True)

    slack: SlackConfig = SlackConfig()
    observability: ObservabilityConfig = ObservabilityConfig()


class LLMConfig(BaseModel):
    """Configuração do modelo LLM usado pelo DiagnosisAgent."""

    model_config = ConfigDict(frozen=True)

    model_name: str = "claude-sonnet-4-20250514"


class RagConfig(BaseModel):
    """RAG: reranking por sinais de domínio e Chain-of-Thought (F6-2).

    ``DomainReranker`` e ``CoTObservabilityRetriever`` existiam e eram testados
    mas nunca eram instanciados em produção. Agora ``app.builders.build_rag``
    monta o retriever a partir daqui.
    """

    model_config = ConfigDict(frozen=True)

    reranker_enabled: bool = True  # Tier 1: fusão de sinais (barato, sem ML extra)
    cross_encoder_enabled: bool = False  # Tier 2: baixa modelo HF — opt-in
    cot_enabled: bool = True  # histórico de buscas + query expansion no ReAct
    # Criticidade por serviço (0..1) usada pelo reranker; desconhecidos = 0.5.
    # Antes vivia em config.yaml na raiz, que nenhum código lia.
    service_criticality_map: dict[str, float] = {
        "payment-svc": 1.0,
        "auth-svc": 0.9,
        "api-gateway": 0.8,
        "database": 0.95,
        "cache": 0.7,
        "debug-svc": 0.1,
    }

    @field_validator("service_criticality_map")
    @classmethod
    def criticality_in_unit_interval(cls, v: dict[str, float]) -> dict[str, float]:
        """Every criticality must be within [0, 1]."""
        bad = {k: x for k, x in v.items() if not 0.0 <= x <= 1.0}
        if bad:
            raise ValueError(f"criticality must be in [0, 1]: {bad}")
        return v


class AppConfig(BaseSettings):
    """Configuracao raiz do AIOps Agent."""

    model_config = SettingsConfigDict(
        yaml_file="config/defaults.yaml",
        yaml_file_encoding="utf-8",
        env_nested_delimiter="__",
        env_prefix="AIOPS_",
        frozen=True,
        extra="ignore",
    )

    thresholds: ThresholdsConfig = ThresholdsConfig()
    safety: SafetyConfig = SafetyConfig()
    blueprint: BlueprintConfig = BlueprintConfig()
    webhook: WebhookConfig = WebhookConfig()
    slack: SlackConfig = SlackConfig()
    notifications: NotificationsConfig = NotificationsConfig()
    mcp: McpConfig = McpConfig()
    llm: LLMConfig = LLMConfig()
    rag: RagConfig = RagConfig()
    monitor: MonitorConfig = MonitorConfig()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Hierarquia de fontes: init > env > dotenv > YAML > file_secret."""
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            YamlConfigSettingsSource(settings_cls),
            file_secret_settings,
        )


def load_config(
    config_path: str | None = None,
    yaml_file: str | Path | None = None,
) -> AppConfig:
    """Carrega configuracao do sistema.

    Prioridade: init params > env vars > .env > YAML file > defaults.
    Se config_path ou yaml_file fornecido, usa aquele YAML em vez do defaults.yaml.
    """
    try:
        effective_path = yaml_file if yaml_file is not None else config_path
        if effective_path is not None:
            path = Path(effective_path)
            if not path.exists():
                print(
                    f"Error: Config file not found: {effective_path}", file=sys.stderr
                )
                raise SystemExit(1)
            # Cria subclasse com yaml_file apontando para o arquivo customizado
            CustomConfig = type(
                "CustomConfig",
                (AppConfig,),
                {
                    "model_config": SettingsConfigDict(
                        yaml_file=str(path),
                        yaml_file_encoding="utf-8",
                        env_nested_delimiter="__",
                        env_prefix="AIOPS_",
                        frozen=True,
                        extra="ignore",
                    )
                },
            )
            return CustomConfig()
        return AppConfig()
    except ValidationError as exc:
        print("Error: Invalid configuration:", file=sys.stderr)
        for error in exc.errors():
            loc = " -> ".join(str(x) for x in error["loc"])
            print(f"  - {loc}: {error['msg']}", file=sys.stderr)
        raise SystemExit(1)


def resolve_llm_model(config: AppConfig | None) -> str:
    """Modelo do LLM: AIOPS_LLM_MODEL (legado, documentado) > llm.model_name > padrão.

    Antes os entrypoints liam só a variável de ambiente, com um literal de
    fallback; `llm.model_name` da config não tinha leitor.
    """
    import os

    from_env = os.environ.get("AIOPS_LLM_MODEL", "").strip()
    if from_env:
        return from_env
    llm = getattr(config, "llm", None)
    return getattr(llm, "model_name", None) or LLMConfig().model_name
