"""Pydantic schemas for every configuration file (P1, P2, P7).

Unknown keys are rejected so typos fail loudly at startup instead of being ignored.
Secrets are never stored in these models, only the names of the environment
variables that hold them.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..observability.errors import CFG_AGENT_UNKNOWN, CFG_SECRET_MISSING, ConfigError

LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _read_secret(env_name: str | None, purpose: str, required: bool) -> str | None:
    if not env_name:
        return None
    value = os.getenv(env_name)
    if not value and required:
        raise ConfigError(
            f"Environment variable {env_name} is not set (needed for {purpose})",
            code=CFG_SECRET_MISSING,
            variable=env_name,
        )
    return value or None


# --------------------------------------------------------------------------- settings.yaml
class PathsConfig(_Strict):
    logs_dir: Path = Path("logs")
    audit_dir: Path = Path("audit")
    vector_store_dir: Path = Path("vector_store")
    reports_dir: Path = Path("reports")
    exports_dir: Path = Path("exports")
    prompts_dir: Path = Path("prompts")


class LoggingConfig(_Strict):
    level: str = "INFO"
    console: bool = True
    per_request_files: bool = True
    log_prompts: bool = False
    rotate_mb: int = Field(10, gt=0)
    backups: int = Field(5, ge=0)
    modules: dict[str, str] = Field(default_factory=dict)

    @field_validator("level")
    @classmethod
    def _level(cls, value: str) -> str:
        value = value.upper()
        if value not in LOG_LEVELS:
            raise ValueError(f"must be one of {sorted(LOG_LEVELS)}")
        return value

    @field_validator("modules")
    @classmethod
    def _module_levels(cls, value: dict[str, str]) -> dict[str, str]:
        result = {name: level.upper() for name, level in value.items()}
        bad = [name for name, level in result.items() if level not in LOG_LEVELS]
        if bad:
            raise ValueError(f"invalid level for {bad}")
        return result


class TracingConfig(_Strict):
    langsmith: bool = False
    project: str = "ReportBox"


class IntakeConfig(_Strict):
    max_file_mb: float = Field(10, gt=0)
    max_chars: int = Field(100_000, gt=0)
    max_unzipped_mb: float = Field(50, gt=0)  # .docx is a zip: cap the decompressed size (zip bombs)
    allowed_extensions: list[str] = Field(default_factory=lambda: [".docx", ".pdf", ".txt", ".md"])


class RerankWeights(_Strict):
    vector: float = Field(0.7, ge=0)
    lexical: float = Field(0.2, ge=0)
    metadata: float = Field(0.1, ge=0)

    @model_validator(mode="after")
    def _sum_to_one(self) -> "RerankWeights":
        if abs(self.vector + self.lexical + self.metadata - 1.0) > 1e-6:
            raise ValueError("weights must add up to 1.0")
        return self


class RagConfig(_Strict):
    top_k: int = Field(3, ge=1)
    full_schema_max_tables: int = Field(12, ge=0)  # catalogs this small go into the SQL context whole
    candidate_k: int = Field(10, ge=1)
    chunk_tokens: int = Field(200, gt=0)
    chunk_overlap: int = Field(50, ge=0)
    min_score: float = Field(0.3, ge=0, le=1)
    max_context_tokens: int = Field(3000, gt=0)
    keep_versions: int = Field(3, ge=1)
    rerank_weights: RerankWeights = Field(default_factory=RerankWeights)

    @model_validator(mode="after")
    def _consistent(self) -> "RagConfig":
        if self.chunk_overlap >= self.chunk_tokens:
            raise ValueError("chunk_overlap must be smaller than chunk_tokens")
        if self.candidate_k < self.top_k:
            raise ValueError("candidate_k must be at least top_k")
        return self


class TotWeights(_Strict):
    semantic: float = Field(0.5, ge=0)
    evidence: float = Field(0.3, ge=0)
    simplicity: float = Field(0.2, ge=0)

    @model_validator(mode="after")
    def _sum_to_one(self) -> "TotWeights":
        if abs(self.semantic + self.evidence + self.simplicity - 1.0) > 1e-6:
            raise ValueError("weights must add up to 1.0")
        return self


class SimplicityCosts(_Strict):
    """simplicity = 1 / (1 + join * joins + subquery * subqueries + cte * CTEs)"""
    join: float = Field(0.1, ge=0)
    subquery: float = Field(0.25, ge=0)
    cte: float = Field(0.1, ge=0)


class TotConfig(_Strict):
    mapping_beam: int = Field(3, ge=1, le=5)
    drafts_per_mapping: int = Field(2, ge=1, le=5)
    beam_width: int = Field(3, ge=1, le=5)
    max_depth: int = Field(6, ge=1, le=6)
    min_score: float = Field(0.6, ge=0, le=1)
    max_seconds: float = Field(300, gt=0)  # time budget for one SQL search (slow or failing LLM provider)
    weights: TotWeights = Field(default_factory=TotWeights)
    simplicity_costs: SimplicityCosts = Field(default_factory=SimplicityCosts)


class WorkflowConfig(_Strict):
    max_clarification_rounds: int = Field(3, ge=0)
    max_sql_rejections: int = Field(3, ge=0)
    max_fix_loops: int = Field(2, ge=0)
    max_report_rejections: int = Field(3, ge=0)


class ConfidenceConfig(_Strict):
    """Business intent, metadata match and SQL validation confidence shown at SQL review."""
    high: float = Field(0.8, ge=0, le=1)                 # at or above: high
    medium: float = Field(0.6, ge=0, le=1)               # at or above: medium; below: low
    open_question_cost: float = Field(0.25, ge=0, le=1)  # business intent lost per question still open
    assumption_cost: float = Field(0.10, ge=0, le=1)     # business intent lost per assumption the SQL makes
    evidence_weight: float = Field(0.5, ge=0, le=1)      # metadata match: weight of the best evidence score;
                                                         # the rest is the SQL's column coverage

    @model_validator(mode="after")
    def _ordered(self) -> "ConfidenceConfig":
        if self.medium > self.high:
            raise ValueError("confidence.medium must not be above confidence.high")
        return self


class VerifierConfig(_Strict):
    numeric_tolerance: float = Field(0.005, ge=0, le=0.1)


class VisualizerConfig(_Strict):
    sample_rows: int = Field(50, ge=1, le=500)  # data rows shown to the LLM (facts cover the rest)
    max_insights: int = Field(5, ge=1, le=10)
    max_charts: int = Field(4, ge=1, le=8)     # charts per report: the main one plus extra views (1 = main only)


class DeliveryConfig(_Strict):
    formats: list[Literal["pdf", "csv", "xlsx"]] = Field(default_factory=lambda: ["pdf", "csv", "xlsx"])
    pdf_table_rows: int = Field(50, ge=1, le=1000)
    chart_dpi: int = Field(150, ge=50, le=600)


class AuthConfig(_Strict):
    """Sign-in and roles. Off by default (local development): everyone acts as admin under a typed name.
    On: users sign in with OIDC (Streamlit st.login, provider set in .streamlit/secrets.toml [auth]) and get a
    role from users_file. See src/auth.py for what each role may do."""
    enabled: bool = False
    users_file: str = "config/users.local.yaml"   # email -> role and domain -> role; git-ignored
    default_role: Literal["", "viewer", "requester", "approver", "admin"] = ""   # for signed-in users not listed
    separate_duties: bool = True   # nobody approves a request they started (enforced in the workflow)


class McpConfig(_Strict):
    transport: Literal["stdio"] = "stdio"
    command: list[str] | None = None   # default: [<python>, -m, src.mcp_server.server]
    call_timeout_s: float = Field(90, gt=0)


class Settings(_Strict):
    environment: Literal["dev", "uat", "prod"] = "dev"
    active_app: str = ""   # blank until an application is created or chosen
    paths: PathsConfig = Field(default_factory=PathsConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    tracing: TracingConfig = Field(default_factory=TracingConfig)
    intake: IntakeConfig = Field(default_factory=IntakeConfig)
    rag: RagConfig = Field(default_factory=RagConfig)
    tot: TotConfig = Field(default_factory=TotConfig)
    workflow: WorkflowConfig = Field(default_factory=WorkflowConfig)
    confidence: ConfidenceConfig = Field(default_factory=ConfidenceConfig)
    verifier: VerifierConfig = Field(default_factory=VerifierConfig)
    visualizer: VisualizerConfig = Field(default_factory=VisualizerConfig)
    delivery: DeliveryConfig = Field(default_factory=DeliveryConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)


# --------------------------------------------------------------------------- llm.yaml
class ProviderConfig(_Strict):
    api_key_env: str | None = None
    base_url: str | None = None
    endpoint: str | None = None
    api_version: str | None = None
    deployment: str | None = None

    def api_key(self, provider: str, required: bool = True) -> str | None:
        return _read_secret(self.api_key_env, f"LLM provider '{provider}'", required)


class LLMProfile(_Strict):
    provider: str
    model: str
    temperature: float = Field(ge=0, le=2)
    max_tokens: int = Field(gt=0)
    timeout_s: float = Field(gt=0)
    retries: int = Field(ge=0, le=10)
    retry_backoff_s: float = Field(1.0, ge=0)


class LLMOverride(_Strict):
    provider: str | None = None
    model: str | None = None
    temperature: float | None = Field(None, ge=0, le=2)
    max_tokens: int | None = Field(None, gt=0)
    timeout_s: float | None = Field(None, gt=0)
    retries: int | None = Field(None, ge=0, le=10)
    retry_backoff_s: float | None = Field(None, ge=0)


class EmbeddingConfig(_Strict):
    provider: str
    model: str


class LLMConfig(_Strict):
    enabled: bool = True
    providers: dict[str, ProviderConfig]
    defaults: LLMProfile
    agents: dict[str, LLMOverride] = Field(default_factory=dict)
    embeddings: EmbeddingConfig

    @field_validator("agents", mode="before")
    @classmethod
    def _empty_agents(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {name: (override or {}) for name, override in value.items()}
        return value

    @model_validator(mode="after")
    def _providers_exist(self) -> "LLMConfig":
        used = {"defaults": self.defaults.provider, "embeddings": self.embeddings.provider}
        used.update({f"agents.{name}": o.provider for name, o in self.agents.items() if o.provider})
        missing = {where: name for where, name in used.items() if name not in self.providers}
        if missing:
            raise ValueError(f"unknown provider(s) {missing}; declare them under providers")
        return self

    def for_agent(self, agent: str) -> LLMProfile:
        if agent not in self.agents:
            raise ConfigError(
                f"Agent '{agent}' has no entry under agents in config/llm.yaml",
                code=CFG_AGENT_UNKNOWN,
                agent=agent,
            )
        merged = self.defaults.model_dump()
        merged.update(self.agents[agent].model_dump(exclude_none=True))
        return LLMProfile(**merged)


# --------------------------------------------------------------------------- databases.yaml
class DatabaseProfile(_Strict):
    adapter: str
    host: str | None = None
    port: int | None = Field(None, gt=0, lt=65536)
    database: str | None = None
    path: str | None = None
    user: str | None = None
    password_env: str | None = None
    schemas: list[str] = Field(default_factory=lambda: ["public"], min_length=1)
    max_rows: int = Field(5000, gt=0)
    preview_rows: int = Field(500, gt=0)
    statement_timeout_ms: int = Field(30_000, gt=0)
    lock_timeout_ms: int = Field(5_000, gt=0)

    @model_validator(mode="after")
    def _limits(self) -> "DatabaseProfile":
        if self.preview_rows > self.max_rows:
            raise ValueError("preview_rows cannot exceed max_rows")
        return self

    def password(self, required: bool = True) -> str | None:
        return _read_secret(self.password_env, f"database user '{self.user}'", required)


# --------------------------------------------------------------------------- apps/<app>.yaml
class AppProfile(_Strict):
    app_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    display_name: str
    database_profile: str
    knowledge_dir: Path
    rag_collection: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,60}$")
    prompt_set: str = "default"
    policy_file: Path | None = None
    glossary_file: Path | None = None
    llm: dict[str, Any] | None = None


# --------------------------------------------------------------------------- effective config
class ReportBoxConfig(_Strict):
    root: Path
    settings: Settings
    llm: LLMConfig
    databases: dict[str, DatabaseProfile]
    app: AppProfile

    @model_validator(mode="after")
    def _cross_checks(self) -> "ReportBoxConfig":
        if self.app.database_profile not in self.databases:
            raise ValueError(
                f"app '{self.app.app_id}' uses database_profile '{self.app.database_profile}', "
                f"which is not in databases.yaml"
            )
        if self.settings.environment == "prod" and self.llm.enabled:
            raise ValueError("llm.enabled must be false when environment is prod")
        return self

    def database(self) -> DatabaseProfile:
        return self.databases[self.app.database_profile]

    def path(self, value: Path | str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else self.root / path
