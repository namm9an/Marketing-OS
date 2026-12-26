"""
App Configuration & Environment Settings
"""

import ipaddress
import socket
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
    LLM_PROVIDER: str = Field(
        default="gemini_api",
        description="Active LLM backend: gemini_api | vertex_ai | aws_bedrock | azure_foundry",
    )
    GEMINI_API_KEY: str = Field(default="", description="API key for Gemini models")
    ALLOW_MOCK_LLM: bool = Field(
        default=False,
        description="Explicit opt-in to permit empty provider credentials outside development/test",
    )
    DEFAULT_MODEL: str = Field(default="gemini-3.8-flash", description="Default LLM model identifier")
    FALLBACK_MODEL: str = Field(
        default="gemini-3.5-flash-lite",
        description="Backup model used when the default model is overloaded (503), retired (404) or unreachable; empty disables",
    )
    # Multi-Cloud LLM Provider Settings (ADC / IAM IRSA / Entra Managed Identity — zero static keys in cloud)
    VERTEX_PROJECT_ID: str = Field(default="", description="GCP project ID for Vertex AI ADC / Workload Identity")
    VERTEX_LOCATION: str = Field(default="us-central1", description="GCP region for Vertex AI")
    AWS_REGION: str = Field(default="", description="AWS region for Amazon Bedrock Runtime")
    BEDROCK_MODEL_ID: str = Field(default="", description="Amazon Bedrock model or inference profile ID")
    AZURE_FOUNDRY_ENDPOINT: str = Field(
        default="",
        description="HTTPS endpoint URL for Azure AI Foundry Model Inference",
    )
    AZURE_FOUNDRY_DEPLOYMENT: str = Field(default="", description="Azure AI Foundry deployment or model name")
    AZURE_FOUNDRY_API_VERSION: str = Field(
        default="2024-05-01-preview",
        description="Azure AI Foundry chat completions API version",
    )
    AZURE_FOUNDRY_TOKEN_SCOPE: str = Field(
        default="https://cognitiveservices.azure.com/.default",
        description="Entra ID OAuth2 resource scope for Azure AI Foundry Managed Identity tokens",
    )
    # Machine-to-Machine (M2M) Authentication & JWKS OIDC JWT Verification
    M2M_JWKS_URL: str = Field(default="", description="Trusted HTTPS JWKS URL for external OIDC JWT verification")
    M2M_JWT_ISSUER: str = Field(default="", description="Required JWT iss claim for external M2M JWTs")
    M2M_JWT_AUDIENCE: str = Field(default="", description="Required JWT aud claim for external M2M JWTs")
    M2M_JWT_CLOCK_SKEW_SECONDS: int = Field(default=30, ge=0, le=60, description="Allowed JWT clock skew in seconds")
    M2M_JWKS_CACHE_TTL_SECONDS: int = Field(default=300, ge=10, le=3600, description="JWKS key cache TTL in seconds")
    M2M_DEFAULT_DAILY_LIMIT: int = Field(default=100, ge=1, le=100000, description="Default daily AI action limit per M2M client")
    M2M_DEFAULT_BURST_LIMIT: int = Field(default=60, ge=1, le=10000, description="Default per-minute burst limit per M2M client")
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
    PUBLIC_BASE_URL: str = Field(
        default="",
        description="Canonical public HTTPS base URL for AgentCard and OpenAPI server metadata",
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
    RECOVERY_BURST_LIMIT: int = Field(
        default=10,
        ge=1,
        le=1000,
        description="Maximum public password-reset/recovery attempts per IP per 60 seconds",
    )
    PASSWORD_RESET_TTL_SECONDS: int = Field(
        default=1800,
        ge=60,
        le=86400,
        description="Default TTL in seconds for admin-issued password reset tokens",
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

    @staticmethod
    def _parse_literal_or_alt_ip(host: str) -> Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]:
        try:
            addr = ipaddress.ip_address(host)
            if addr.version == 6 and addr.ipv4_mapped is not None:
                return addr.ipv4_mapped
            return addr
        except ValueError:
            pass
        # Catch alternate IPv4 encodings (short 127.1, decimal 2130706433, hex 0x7f000001).
        try:
            packed = socket.inet_aton(host)
            return ipaddress.IPv4Address(packed)
        except OSError:
            return None

    @staticmethod
    def _validate_external_https_url(url: str, *, field_name: str, strict_prod: bool) -> None:
        cleaned = (url or "").strip()
        if not cleaned:
            return
        if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
            raise ValueError(f"{field_name} must not contain whitespace or control characters.")
        parsed = urlparse(cleaned)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError(f"{field_name} must not embed credentials.")
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if not host:
            raise ValueError(f"{field_name} must include a valid hostname.")
        if host in ("metadata.google.internal", "metadata.goog", "instance-data"):
            raise ValueError(f"{field_name} cannot target cloud metadata host {host!r}.")
        addr = Settings._parse_literal_or_alt_ip(host)
        if addr is not None:
            if addr.is_link_local or addr.is_multicast or addr.is_reserved or addr.is_unspecified:
                raise ValueError(f"{field_name} cannot target link-local or reserved address {host!r}.")
            if strict_prod and (addr.is_private or addr.is_loopback):
                raise ValueError(f"{field_name} cannot target private or loopback address {host!r} in production.")
        if strict_prod:
            if parsed.scheme != "https":
                raise ValueError(f"{field_name} must use https:// outside development/test.")
            if host == "localhost" or host.endswith(".localhost"):
                raise ValueError(f"{field_name} cannot target loopback host {host!r} in production.")
        else:
            if parsed.scheme not in ("http", "https"):
                raise ValueError(f"{field_name} must use http:// or https://.")

    def normalized_llm_provider(self) -> str:
        provider = (self.LLM_PROVIDER or "gemini_api").strip().lower()
        if provider not in ("gemini_api", "vertex_ai", "aws_bedrock", "azure_foundry"):
            raise ValueError(
                f"Unsupported LLM_PROVIDER {self.LLM_PROVIDER!r}; "
                "must be one of: gemini_api, vertex_ai, aws_bedrock, azure_foundry."
            )
        return provider

    def is_live_llm_configured(self) -> bool:
        provider = self.normalized_llm_provider()
        if provider == "gemini_api":
            return bool((self.GEMINI_API_KEY or "").strip())
        if provider == "vertex_ai":
            return bool((self.VERTEX_PROJECT_ID or "").strip() and (self.VERTEX_LOCATION or "").strip())
        if provider == "aws_bedrock":
            return bool((self.AWS_REGION or "").strip() and (self.BEDROCK_MODEL_ID or "").strip())
        if provider == "azure_foundry":
            return bool(
                (self.AZURE_FOUNDRY_ENDPOINT or "").strip()
                and (self.AZURE_FOUNDRY_DEPLOYMENT or "").strip()
            )
        return False

    @model_validator(mode="after")
    def validate_production_settings(self) -> "Settings":
        env = (self.ENVIRONMENT or "development").strip().lower()
        is_prod = env not in ("development", "dev", "test", "testing")
        provider = self.normalized_llm_provider()
        self.LLM_PROVIDER = provider
        if (self.AZURE_FOUNDRY_ENDPOINT or "").strip():
            self._validate_external_https_url(
                self.AZURE_FOUNDRY_ENDPOINT,
                field_name="AZURE_FOUNDRY_ENDPOINT",
                strict_prod=is_prod,
            )
        if (self.M2M_JWKS_URL or "").strip():
            self._validate_external_https_url(
                self.M2M_JWKS_URL,
                field_name="M2M_JWKS_URL",
                strict_prod=is_prod,
            )
        if (self.PUBLIC_BASE_URL or "").strip():
            self._validate_external_https_url(
                self.PUBLIC_BASE_URL,
                field_name="PUBLIC_BASE_URL",
                strict_prod=is_prod,
            )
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
        if is_prod:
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
            if not self.is_live_llm_configured() and not self.ALLOW_MOCK_LLM:
                if provider == "gemini_api":
                    raise ValueError(
                        f"GEMINI_API_KEY is required outside development/test ('{self.ENVIRONMENT}'). "
                        "Configure GEMINI_API_KEY or explicitly set ALLOW_MOCK_LLM=true."
                    )
                raise ValueError(
                    f"LLM_PROVIDER={provider!r} is missing required cloud identity/endpoint configuration "
                    f"outside development/test ('{self.ENVIRONMENT}'). "
                    "Configure provider settings or explicitly set ALLOW_MOCK_LLM=true."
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
