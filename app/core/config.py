"""
App Configuration & Environment Settings
"""

import ipaddress
from pathlib import Path
from typing import List, Optional, Union
from urllib.parse import urlparse
from pydantic import Field, AliasChoices, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DATA_DIR = BASE_DIR / "app" / "data"
DEFAULT_DB_PATH = DATA_DIR / "marketing_os.db"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    PROJECT_NAME: str = Field(default="Marketing OS v2.0", description="Project display name")
    VERSION: str = Field(default="2.0.0", description="Current application version")
    ENVIRONMENT: str = Field(
        default="development",
        description="Deployment environment (e.g. development, test, staging, production)",
    )
    BASE_DIR: Path = Field(default=BASE_DIR, description="Absolute root directory of project")

    # Enterprise Identity & Industry Vertical (Parameterizable)
    TARGET_ORGANIZATION: str = Field(
        default="Your organization",
        description="Name of the operator's organization",
    )
    TARGET_INDUSTRY: str = Field(
        default="Enterprise AI & GPU Cloud",
        description="Target industry and competitive market domain",
    )

    # LLM Settings
    GEMINI_API_KEY: str = Field(default="", description="API key for Gemini models")
    ALLOW_MOCK_LLM: bool = Field(
        default=False,
        description="Explicit opt-in to permit empty GEMINI_API_KEY outside development/test",
    )
    DEFAULT_MODEL: str = Field(default="gemini-3.8-flash", description="Default LLM model identifier")
    FALLBACK_MODEL: str = Field(
        default="gemini-3.5-flash-lite",
        description="Backup model used when the default model is overloaded (503), retired (404) or unreachable; empty disables",
    )
    GEMINI_DAILY_LIMIT: int = Field(default=200, description="Daily limit for Gemini API calls")
    RETRIEVAL_EXPAND_TAXONOMY: bool = Field(
        default=True, description="Enable the benchmarked taxonomy expansion in product retrieval",
    )
    VISITOR_DAILY_LIMIT: int = Field(default=10, description="Daily limit for visitor AI actions")
    IP_DAILY_LIMIT: int = Field(default=50, description="Daily abuse ceiling limit per IP address")

    # Security & Browser Boundary
    SESSION_COOKIE_SECURE: bool = Field(
        default=False,
        description="Enable Secure attribute on session cookies in HTTPS production",
    )
    ALLOW_LOCALHOST_ORIGINS_IN_PROD: bool = Field(
        default=False,
        description="Explicit opt-in to permit localhost/loopback origins outside development/test",
    )
    ENFORCE_CSRF: Optional[bool] = Field(
        default=None,
        description="Enforce double-submit CSRF token on mutating API calls; defaults to True outside dev/test",
    )
    LOGIN_BURST_LIMIT: int = Field(
        default=30,
        description="Maximum POST /api/login attempts per IP per 60 seconds",
    )
    READ_BURST_LIMIT: int = Field(
        default=120,
        description="Maximum heavy GET API requests per IP per 60 seconds",
    )
    SYNC_REQUEST_DEADLINE_SECONDS: float = Field(
        default=60.0,
        description="Wall-clock deadline budget in seconds for synchronous AI HTTP requests",
    )
    ASYNC_JOB_DEADLINE_SECONDS: float = Field(
        default=180.0,
        description="Wall-clock deadline budget in seconds for background async jobs",
    )
    ALLOWED_ORIGINS: Union[str, List[str]] = Field(
        default_factory=lambda: [
            "http://localhost:5000",
            "http://127.0.0.1:5000",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        description="Allowed CORS frontend origins",
    )
    TRUST_FORWARDED_FOR: bool = Field(
        default=False,
        description="Trust X-Forwarded-For header only when explicitly enabled",
    )
    TRUSTED_PROXIES: Union[str, List[str]] = Field(
        default_factory=list,
        description="List of trusted proxy IP addresses",
    )
    NUM_PROXIES: int = Field(
        default=1,
        description="Number of reverse proxy hops if using ProxyFix middleware",
    )

    # Auth & Abuse Controls
    ADMIN_USER: str = Field(
        default="admin",
        validation_alias=AliasChoices("ADMIN_USER", "APP_USERNAME"),
        description="Admin username",
    )
    ADMIN_PASSWORD: str = Field(
        default="marketing2026",
        validation_alias=AliasChoices("ADMIN_PASSWORD", "APP_PASSWORD"),
        description="Admin password",
    )
    LOGIN_MAX_ATTEMPTS: int = Field(
        default=5,
        description="Max failed login attempts before throttling",
    )
    LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = Field(
        default=300,
        description="Time window in seconds for failed login rate limiting",
    )

    # LangFuse & LangSmith Observability Settings
    LANGFUSE_PUBLIC_KEY: str = Field(default="", repr=False, description="LangFuse public key")
    LANGFUSE_SECRET_KEY: str = Field(default="", repr=False, description="LangFuse secret key")
    LANGFUSE_HOST: str = Field(default="https://cloud.langfuse.com", description="LangFuse host endpoint")
    LANGSMITH_TRACING: bool = Field(default=False, description="Enable LangSmith tracing callbacks")
    LANGSMITH_API_KEY: str = Field(default="", repr=False, description="LangSmith API key")
    LANGSMITH_PROJECT: str = Field(default="marketing-os", description="LangSmith project name")
    LANGSMITH_ENDPOINT: str = Field(default="https://api.smith.langchain.com", description="LangSmith endpoint")

    # Structured Logging, OpenTelemetry & Metrics Settings
    LOG_LEVEL: str = Field(default="INFO", description="Root structured log level")
    OTEL_ENABLED: bool = Field(default=True, description="Enable OpenTelemetry tracing spans")
    OTEL_SERVICE_NAME: str = Field(default="assay-api", description="OpenTelemetry service.name attribute")
    OTEL_EXPORTER_OTLP_ENDPOINT: str = Field(
        default="",
        description="OTLP HTTP exporter endpoint; empty keeps tracing local-only with zero outbound calls",
    )
    OTEL_EXPORTER_OTLP_HEADERS: str = Field(
        default="",
        repr=False,
        description="Optional comma-separated k=v headers for OTLP HTTP exporter",
    )
    METRICS_AUTH_TOKEN: str = Field(
        default="",
        repr=False,
        description="Optional Bearer token protecting /metrics; when unset, loopback or admin session required",
    )

    # Database: DB_PATH is the SQLite fallback; DATABASE_URL enables PostgreSQL + pgvector
    DB_PATH: Path = Field(default=DEFAULT_DB_PATH, description="SQLite database path")
    DATABASE_URL: str = Field(
        default="",
        description="PostgreSQL connection URI; empty falls back to SQLite DB_PATH",
    )
    REDIS_URL: str = Field(
        default="",
        description="Redis 7 connection URI; empty falls back to DB-backed state/quotas",
    )
    PG_POOL_MIN: int = Field(default=1, ge=1, le=50, description="Minimum PostgreSQL pool size")
    PG_POOL_MAX: int = Field(default=10, ge=1, le=100, description="Maximum PostgreSQL pool size")
    EMBEDDING_PROVIDER: str = Field(
        default="gemini",
        description="Embedding provider: gemini | local_hash | none",
    )
    EMBEDDING_MODEL: str = Field(
        default="gemini-embedding-001",
        description="Embedding model identifier matching EMBEDDING_DIM",
    )
    EMBEDDING_DIM: int = Field(
        default=768,
        ge=1,
        le=4096,
        description="Vector embedding dimension matching pgvector schema",
    )
    JOB_EXECUTION_MODE: str = Field(
        default="auto",
        description="Async job execution mode: auto | thread | redis",
    )

    @model_validator(mode="after")
    def validate_production_settings(self) -> "Settings":
        env = (self.ENVIRONMENT or "development").strip().lower()
        if self.TRUST_FORWARDED_FOR:
            raw_proxies = self.TRUSTED_PROXIES
            if isinstance(raw_proxies, str):
                raw_proxies = [p.strip() for p in raw_proxies.split(",") if p.strip()]
            proxies = [str(proxy).strip() for proxy in raw_proxies if str(proxy).strip()]
            if not proxies:
                raise ValueError(
                    "TRUSTED_PROXIES must name at least one proxy IP or CIDR when "
                    "TRUST_FORWARDED_FOR is enabled."
                )
            for proxy in proxies:
                try:
                    if "/" in proxy:
                        ipaddress.ip_network(proxy, strict=False)
                    else:
                        ipaddress.ip_address(proxy)
                except ValueError as exc:
                    raise ValueError(
                        "TRUSTED_PROXIES entries must be valid IP addresses or CIDRs. "
                        f"Invalid value: {proxy!r}."
                    ) from exc
            self.TRUSTED_PROXIES = proxies
        if env not in ("development", "dev", "test", "testing"):
            if self.ADMIN_PASSWORD == "marketing2026":
                raise ValueError(
                    f"Insecure default ADMIN_PASSWORD is prohibited outside development ('{self.ENVIRONMENT}'). "
                    "Configure a strong ADMIN_PASSWORD in your environment variables."
                )
            if not self.SESSION_COOKIE_SECURE:
                raise ValueError(
                    f"SESSION_COOKIE_SECURE must be True outside development/test ('{self.ENVIRONMENT}'). "
                    "Insecure session cookies are prohibited in production/staging environments."
                )
            if not (self.GEMINI_API_KEY or "").strip() and not self.ALLOW_MOCK_LLM:
                raise ValueError(
                    f"GEMINI_API_KEY is required outside development/test ('{self.ENVIRONMENT}'). "
                    "Configure GEMINI_API_KEY or explicitly set ALLOW_MOCK_LLM=true."
                )
            origins = self.get_allowed_origins()
            if not origins:
                raise ValueError(
                    f"ALLOWED_ORIGINS must specify at least one explicit origin outside development/test ('{self.ENVIRONMENT}')."
                )
            for origin in origins:
                if origin == "*":
                    raise ValueError(
                        f"Wildcard '*' in ALLOWED_ORIGINS is prohibited outside development/test ('{self.ENVIRONMENT}')."
                    )
                parsed = urlparse(origin)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    raise ValueError(
                        f"Invalid origin {origin!r} in ALLOWED_ORIGINS outside development/test ('{self.ENVIRONMENT}'). "
                        "Origins must include http:// or https:// and a host."
                    )
                host = (parsed.hostname or "").strip().lower()
                if not self.ALLOW_LOCALHOST_ORIGINS_IN_PROD and host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
                    raise ValueError(
                        f"Loopback origin {origin!r} in ALLOWED_ORIGINS is prohibited outside development/test "
                        f"('{self.ENVIRONMENT}'). Set ALLOW_LOCALHOST_ORIGINS_IN_PROD=true only for local testing."
                    )
        return self

    def csrf_enforced(self) -> bool:
        if self.ENFORCE_CSRF is not None:
            return bool(self.ENFORCE_CSRF)
        env = (self.ENVIRONMENT or "development").strip().lower()
        return env not in ("development", "dev", "test", "testing")

    def get_allowed_origins(self) -> List[str]:
        if isinstance(self.ALLOWED_ORIGINS, str):
            return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]
        return list(self.ALLOWED_ORIGINS)


settings = Settings()
